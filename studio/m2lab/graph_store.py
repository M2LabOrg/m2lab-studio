"""Lightweight GraphRAG store for engineering documents: SQLite, no services.

Why not Microsoft GraphRAG / LightRAG / nano-graphrag? They are excellent but
call an LLM on every chunk while indexing (cost on the user's OpenRouter bill)
and need extra services or vector stores. Engineering documents are full of
*hard identifiers* (drawing numbers, part numbers, revisions, materials,
standards), so M2Lab Studio builds the graph from those deterministically, lets the
agent add relations it discovers, and keeps a citation on every edge.

Retrieval ("graph RAG") = find seed nodes that match the question (FTS5 or
LIKE), expand their k-hop neighbourhood, and return the facts with their
evidence (file + location + snippet) so an answer can cite them.

Stdlib only. Used by the agent, the Flask app and the ``graph`` MCP server.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id         TEXT PRIMARY KEY,
    type       TEXT NOT NULL,
    label      TEXT NOT NULL,
    props      TEXT DEFAULT '{}',
    first_seen REAL,
    last_seen  REAL
);
CREATE TABLE IF NOT EXISTS edges (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    src       TEXT NOT NULL,
    rel       TEXT NOT NULL,
    dst       TEXT NOT NULL,
    props     TEXT DEFAULT '{}',
    file      TEXT,
    loc       TEXT,
    snippet   TEXT,
    job_id    TEXT,
    origin    TEXT DEFAULT 'rules',
    created   REAL,
    UNIQUE(src, rel, dst, file)
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
"""


def norm_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip()).upper()


def node_id(ntype: str, key: str) -> str:
    return f"{ntype}:{norm_key(key)}"


class GraphStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(_SCHEMA)
            try:
                c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(id UNINDEXED, label, type UNINDEXED)")
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ── writes ──────────────────────────────────────────────────────────────
    def upsert_node(self, ntype: str, label: str, props: dict | None = None, c: sqlite3.Connection | None = None) -> str:
        nid = node_id(ntype, label)
        now = time.time()

        def _do(conn: sqlite3.Connection):
            row = conn.execute("SELECT props FROM nodes WHERE id=?", (nid,)).fetchone()
            if row:
                merged = {**json.loads(row["props"] or "{}"), **(props or {})}
                conn.execute("UPDATE nodes SET props=?, last_seen=? WHERE id=?", (json.dumps(merged), now, nid))
            else:
                conn.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?)",
                             (nid, ntype, str(label).strip()[:200], json.dumps(props or {}), now, now))
                if self.fts:
                    conn.execute("INSERT INTO nodes_fts(id, label, type) VALUES (?,?,?)", (nid, str(label), ntype))

        if c is not None:
            _do(c)
        else:
            with self._lock, self._conn() as conn:
                _do(conn)
        return nid

    def add_fact(self, src: tuple[str, str], rel: str, dst: tuple[str, str], *, file: str = "", loc: str = "",
                 snippet: str = "", job_id: str = "", origin: str = "rules", props: dict | None = None) -> None:
        with self._lock, self._conn() as c:
            s = self.upsert_node(src[0], src[1], c=c)
            d = self.upsert_node(dst[0], dst[1], c=c)
            c.execute(
                "INSERT OR REPLACE INTO edges(src, rel, dst, props, file, loc, snippet, job_id, origin, created)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (s, rel, d, json.dumps(props or {}), file, loc, (snippet or "")[:300], job_id, origin, time.time()),
            )

    def add_facts(self, facts: list[dict], job_id: str = "") -> int:
        n = 0
        for f in facts:
            try:
                self.add_fact((f["src_type"], f["src"]), f["rel"], (f["dst_type"], f["dst"]), file=f.get("file", ""),
                              loc=f.get("loc", ""), snippet=f.get("snippet", ""), job_id=job_id,
                              origin=f.get("origin", "rules"), props=f.get("props"))
                n += 1
            except (KeyError, sqlite3.Error):
                continue
        return n

    def drop_rules_edges(self, job_id: str) -> int:
        """Forget the document structure Studio's rules wrote for one job (it is written again).
        Drawings, parts and the AI's links stay."""
        rels = ("has_section", "has_figure", "has_table", "has_formula", "cites", "refers_to")
        with self._lock, self._conn() as c:
            n = c.execute(f"DELETE FROM edges WHERE job_id=? AND origin='rules' AND rel IN ({','.join('?' * len(rels))})",
                          (job_id, *rels)).rowcount
            c.execute("DELETE FROM nodes WHERE id NOT IN (SELECT src FROM edges) AND id NOT IN (SELECT dst FROM edges)")
            if self.fts:
                c.execute("DELETE FROM nodes_fts WHERE id NOT IN (SELECT id FROM nodes)")
        return n

    def merge(self, old_id: str, ntype: str, label: str) -> str:
        """Fold one node into another (created if needed): its links move over, the old node goes."""
        new_id = node_id(ntype, label)
        if new_id == old_id:
            return new_id
        with self._lock, self._conn() as c:
            if not c.execute("SELECT 1 FROM nodes WHERE id=?", (old_id,)).fetchone():
                return new_id
            self.upsert_node(ntype, label, c=c)
            for col in ("src", "dst"):
                c.execute(f"UPDATE OR IGNORE edges SET {col}=? WHERE {col}=?", (new_id, old_id))
            c.execute("DELETE FROM edges WHERE src=? OR dst=?", (old_id, old_id))
            c.execute("DELETE FROM nodes WHERE id=?", (old_id,))
            if self.fts:
                c.execute("DELETE FROM nodes_fts WHERE id=?", (old_id,))
        return new_id

    def tidy(self) -> int:
        """Make older agent links agree with Studio's names (see graph_build.tidy_agent_facts)."""
        from .graph_build import YEAR, ref_label

        moves = []
        with self._conn() as c:
            rows = c.execute("SELECT e.rel, s.id AS sid, s.type AS stype, s.label AS slabel, d.id AS did, d.type AS dtype,"
                             " d.label AS dlabel FROM edges e JOIN nodes s ON s.id=e.src JOIN nodes d ON d.id=e.dst").fetchall()
        for r in rows:
            if r["rel"] == "authored_by" and r["dtype"] == "concept":
                moves.append((r["did"], "person", r["dlabel"]))
            elif r["rel"] == "has_revision" and r["stype"] == "drawing" and len(r["dlabel"]) <= 3:
                moves.append((r["did"], "revision", f"{r['slabel']} rev {r['dlabel']}"))
            elif r["rel"] == "cites" and r["dtype"] in {"document", "concept"} and YEAR.search(r["dlabel"]):
                moves.append((r["did"], "reference", ref_label(r["dlabel"])))
        done = set()
        for old, ntype, label in moves:
            if old not in done:
                done.add(old)
                self.merge(old, ntype, label)
        return len(done)

    # ── reads ───────────────────────────────────────────────────────────────
    def get_node(self, nid: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM nodes WHERE id=?", (nid,)).fetchone()
        return _node(row) if row else None

    def find_nodes(self, text: str, limit: int = 10, ntype: str | None = None) -> list[dict]:
        text = (text or "").strip()
        if not text:
            return []
        out: dict[str, dict] = {}
        with self._conn() as c:
            # exact identifiers first (part / drawing numbers)
            for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_./]{2,}", text):
                for row in c.execute("SELECT * FROM nodes WHERE UPPER(label)=?", (norm_key(tok),)):
                    out[row["id"]] = _node(row)
            if self.fts and len(out) < limit:
                terms = [t for t in re.findall(r"\w{3,}", text)][:12]
                if terms:
                    q = " OR ".join(f'"{t}"' for t in terms)
                    try:
                        for row in c.execute(
                            "SELECT n.* FROM nodes_fts f JOIN nodes n ON n.id=f.id WHERE nodes_fts MATCH ? LIMIT ?",
                            (q, limit * 3),
                        ):
                            out.setdefault(row["id"], _node(row))
                    except sqlite3.OperationalError:
                        pass
            if len(out) < limit:
                for row in c.execute("SELECT * FROM nodes WHERE label LIKE ? LIMIT ?", (f"%{text[:60]}%", limit)):
                    out.setdefault(row["id"], _node(row))
        nodes = list(out.values())
        if ntype:
            nodes = [n for n in nodes if n["type"] == ntype]
        return nodes[:limit]

    def edges_of(self, nid: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM edges WHERE src=? OR dst=?", (nid, nid)).fetchall()
        return [dict(r) for r in rows]

    def neighbourhood(self, seeds: list[str], hops: int = 2, max_edges: int = 80) -> tuple[list[dict], list[dict]]:
        seen_nodes: set[str] = set(seeds)
        edges: dict[int, dict] = {}
        queue = deque((s, 0) for s in seeds)
        while queue and len(edges) < max_edges:
            nid, depth = queue.popleft()
            if depth >= hops:
                continue
            for e in self.edges_of(nid):
                edges[e["id"]] = e
                other = e["dst"] if e["src"] == nid else e["src"]
                if other not in seen_nodes:
                    seen_nodes.add(other)
                    queue.append((other, depth + 1))
        nodes = [n for n in (self.get_node(i) for i in seen_nodes) if n]
        return nodes, list(edges.values())[:max_edges]

    def search(self, question: str, hops: int = 2, limit: int = 8) -> dict:
        """GraphRAG retrieval: seeds + neighbourhood + cited facts."""
        seeds = self.find_nodes(question, limit=limit)
        nodes, edges = self.neighbourhood([s["id"] for s in seeds], hops=hops)
        labels = {n["id"]: n["label"] for n in nodes}
        facts = []
        for e in edges:
            facts.append({
                "fact": f"{labels.get(e['src'], e['src'])} —{e['rel']}→ {labels.get(e['dst'], e['dst'])}",
                "source": f"{e['file']} ({e['loc']})" if e.get("loc") else e.get("file", ""),
                "file": e.get("file", ""),  # filter on this, not on "source": file names can contain " ("
                "snippet": e.get("snippet", ""),
                "origin": e.get("origin", "rules"),
            })
        return {"seeds": seeds, "nodes": nodes, "edges": edges, "facts": facts}

    def where_used(self, part: str) -> list[dict]:
        out = []
        for n in self.find_nodes(part, limit=5):
            for e in self.edges_of(n["id"]):
                if e["dst"] == n["id"] and e["rel"] in {"contains_part", "lists_part", "uses"}:
                    out.append(e)
        return out

    def revisions_of(self, drawing_number: str) -> list[dict]:
        nid = node_id("drawing", drawing_number)
        revs = []
        for e in self.edges_of(nid):
            if e["rel"] == "has_revision":
                node = self.get_node(e["dst"])
                if node:
                    # rev and sha256 are recorded on the has_revision edge (one per file), not on the node
                    try:
                        eprops = json.loads(e.get("props") or "{}")
                    except ValueError:
                        eprops = {}
                    revs.append({**node, "props": {**(node.get("props") or {}), **eprops},
                                 "file": e["file"], "loc": e["loc"], "job_id": e["job_id"]})
        return revs

    def export(self, limit: int = 600, job_ids: set[str] | None = None) -> dict:
        """The graph, or with ``job_ids`` only what those jobs added (a project's own part)."""
        with self._conn() as c:
            if job_ids is None:
                nodes = [_node(r) for r in c.execute("SELECT * FROM nodes ORDER BY last_seen DESC LIMIT ?", (limit,))]
                ids = {n["id"] for n in nodes}
                edges = [dict(r) for r in c.execute("SELECT * FROM edges ORDER BY created DESC LIMIT ?", (limit * 3,))
                         if r["src"] in ids and r["dst"] in ids]
                return {"nodes": nodes, "edges": edges}
            edges = [dict(r) for r in c.execute("SELECT * FROM edges ORDER BY created DESC") if r["job_id"] in job_ids][: limit * 3]
            ids = {e["src"] for e in edges} | {e["dst"] for e in edges}
            nodes = [_node(r) for r in c.execute("SELECT * FROM nodes") if r["id"] in ids][:limit]
        return {"nodes": nodes, "edges": edges}

    def stats(self) -> dict:
        with self._conn() as c:
            n = c.execute("SELECT type, COUNT(*) AS k FROM nodes GROUP BY type").fetchall()
            e = c.execute("SELECT COUNT(*) AS k FROM edges").fetchone()
        return {"nodes": {r["type"]: r["k"] for r in n}, "edges": e["k"]}


def _node(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["props"] = json.loads(d.get("props") or "{}")
    return d


def format_context(result: dict, max_facts: int = 40) -> str:
    """Markdown context block for an LLM, with numbered citations."""
    if not result["facts"]:
        return "No matching entities in the knowledge graph."
    lines = ["Knowledge graph facts (cite as [G#]):"]
    for i, f in enumerate(result["facts"][:max_facts], start=1):
        src = f" — source: {f['source']}" if f["source"] else ""
        snip = f' — "{f["snippet"][:120]}"' if f.get("snippet") else ""
        lines.append(f"[G{i}] {f['fact']}{src}{snip}")
    return "\n".join(lines)
