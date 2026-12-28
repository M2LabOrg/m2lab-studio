"""Fill the knowledge graph from what Studio already read, without extra AI calls.

``rules.graph_facts`` knows drawings and parts lists. Papers, reports and notes got nothing from it,
so their part of the graph was only the few links the agent chose to add. Here Studio writes a
document's own structure: its title, authors, journal, sections, figures, tables, formulas and
references, each with the page it is on. It also tidies the agent's links (authors become people,
revisions get the drawing's name, references get one short name) and hangs every file on its
project, so each project is one clear cluster.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .graph_store import node_id

ROLE = re.compile(r"^\[(\w+)\]\s*")
REF_SPLIT = re.compile(r"(?:^|\s)\d{1,3}[.)]\s+(?=[A-ZÀ-Ý][\w'’-]+,\s)")
YEAR = re.compile(r"\((\d{4})[a-z]?\)|\b(19\d{2}|20\d{2})\b")
FIG = re.compile(r"^\s*(FIGURE|Figure|Fig\.)\s*(\d+[a-z]?)\b[.:]?\s*(.*)", re.S)
TAB = re.compile(r"^\s*(TABLE|Table)\s*(\d+[a-z]?)\b[.:]?\s*(.*)", re.S)
DRAWING_TYPES = {"engineering_drawing", "cad_model"}
# "see Figure 3", "Fig. 2a", "Table 1" in running text
MENTION = re.compile(r"\b(Figure|FIGURE|Fig\.|Table|TABLE)\s*(\d+[a-z]?)\b")
# a numbered citation glued to a word: "ecosystems.3", "collapse,12"
NUM_CITE = re.compile(r"[a-z\)][.,;]?(\d{1,2})(?=[\s,;)]|$)")


def _text(e: dict) -> str:
    return ROLE.sub("", str(e.get("user_text") or e.get("text") or "")).strip()


def _short(s: str, n: int = 90) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def doc_label(fx: dict) -> str:
    """The name a document has in the graph: its title when Studio knows one, else the file name."""
    if fx.get("doc_type") in DRAWING_TYPES:
        return fx["name"]
    tb = fx.get("title_block") or {}
    title = (tb.get("title") or {}).get("value") if isinstance(tb.get("title"), dict) else None
    title = title or (fx.get("metadata") or {}).get("Title") or ""
    title = " ".join(str(title).split())
    return title[:200] if len(title) >= 6 else fx["name"]


def ref_label(text: str) -> str:
    """A reference as people cite it: "Erikstad et al. 2013" or "Wilks 2011"."""
    t = " ".join(text.split())
    m = YEAR.search(t)
    year = (m.group(1) or m.group(2)) if m else ""
    head = t[: m.start()] if m else t[:80]
    first = re.split(r"[,(]", head, maxsplit=1)[0].strip()
    first = re.sub(r"\s+[A-Z]\.?$", "", first).strip() or head[:40].strip()
    many = head.count(",") >= 3 or " et al" in head or "&" in head or " and " in head
    return f"{first}{' et al.' if many else ''} {year}".strip()


def _is_section(t: str) -> bool:
    words = t.split()
    return (2 <= len(t) <= 60 and 1 <= len(words) <= 9 and t[0].isupper() and not t.endswith((".", ",", ";", ":"))
            and not re.search(r"\d{3,}", t) and not t.isupper() or t in {"References", "Acknowledgements", "Introduction"})


def _people(value: str) -> list[str]:
    parts = re.split(r"\s*(?:,|;|\band\b|&)\s*", value or "")
    return [p.strip() for p in parts if len(p.strip()) > 3 and " " in p.strip()][:12]


def document_facts(fx: dict) -> list[dict]:
    """Structure of a non-drawing document, each piece cited to its page."""
    if fx.get("doc_type") in DRAWING_TYPES:
        return []
    facts: list[dict] = []
    name = fx["name"]
    doc = ("document", doc_label(fx))

    def fact(src, rel, dst, loc="", snippet="", props=None):
        facts.append({"src_type": src[0], "src": src[1], "rel": rel, "dst_type": dst[0], "dst": dst[1],
                      "file": name, "loc": loc, "snippet": snippet[:300], "props": props or {}, "origin": "rules"})

    tb = fx.get("title_block") or {}
    val = lambda k: (tb.get(k) or {}).get("value") if isinstance(tb.get(k), dict) else None  # noqa: E731
    if doc[1] != name:
        fact(doc, "stored_as", ("file", name))
    for person in _people(val("author") or (fx.get("metadata") or {}).get("Author") or ""):
        fact(doc, "authored_by", ("person", person), (tb.get("author") or {}).get("loc", ""))
    if val("journal"):
        fact(doc, "published_in", ("journal", val("journal")), (tb.get("journal") or {}).get("loc", ""),
             props={"year": val("year")} if val("year") else None)

    evidence = [e for e in fx.get("evidence") or [] if isinstance(e, dict) and e.get("kind", "text") == "text"]
    in_refs = False
    refs_text: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    people = {p.lower() for p in _people(val("author") or "")}
    section = None                       # the section the text is in, once there is one
    body: dict[str, list[tuple[str, str]]] = {}  # section → its running text, for mentions and citations
    parent = lambda: section or doc       # noqa: E731
    for e in evidence:
        role, t, loc = e.get("role"), _text(e), e.get("loc", "")
        if not t:
            continue
        if role == "heading" and _is_section(t) and t.lower() not in people:
            in_refs = t.lower().startswith("reference")
            if not in_refs and t.lower() not in {"acknowledgements", "acknowledgments"}:
                section = ("section", t)
                if section not in seen:
                    seen.add(section)
                    fact(doc, "has_section", section, loc)
            continue
        if not in_refs and role in {"heading", "paragraph"} and section and t.lower() not in people:
            body.setdefault(section[1], []).append((t, loc))
        if role == "caption":
            for rx, kind in ((FIG, "figure"), (TAB, "table")):
                m = rx.match(t)
                # "Figure 1, below, and Figure 2…" is a mention in running text, not the figure's caption
                if m and re.match(r"[,;)]|and\b|below|above", m.group(3).strip()):
                    m = None
                if m and (kind, m.group(2)) not in seen:
                    seen.add((kind, m.group(2)))
                    label = f"{doc[1][:40]} · {kind.title()} {m.group(2)}"
                    fact(parent(), f"has_{kind}", (kind, label), loc, m.group(3), {"number": m.group(2), "page": e.get("page"),
                                                                             "caption": _short(m.group(3), 280), "evidence": e.get("id")})
            continue
        if role == "equation":
            n = len([k for k in seen if k[0] == "formula"]) + 1
            seen.add(("formula", str(n)))
            fact(parent(), "has_formula", ("formula", f"{doc[1][:40]} · Formula {e.get('number') or n}"), loc, t,
                 {"latex": t[:500], "page": e.get("page"), "evidence": e.get("id")})
            continue
        if in_refs and role in {None, "paragraph"} and e.get("id"):
            refs_text.append((t, loc))
    # references are often one long run of text: "1. Erikstad, K. E., … 2. Wilks, D. (2011) …"
    joined = " ".join(t for t, _ in refs_text)
    loc = refs_text[0][1] if refs_text else ""
    numbered: dict[str, str] = {}
    refs: list[str] = []
    nums = [m.group(1) for m in re.finditer(r"(?:^|\s)(\d{1,3})[.)]\s+(?=[A-ZÀ-Ý][\w'’-]+,\s)", joined)]
    for i, part in enumerate(REF_SPLIT.split(joined)[1:]):
        part = part.strip()
        if len(part) < 12 or not YEAR.search(part):
            continue
        label = ref_label(part)
        if len(label) > 4 and ("reference", label) not in seen:
            seen.add(("reference", label))
            refs.append(label)
            if i < len(nums):
                numbered[nums[i]] = label
            fact(doc, "cites", ("reference", label), loc, part, {"full": _short(part, 400)})
    # what each section shows and leans on: "see Figure 3", "Erikstad et al.", "ecosystems.3"
    shown = {(k[0], k[1]) for k in seen}
    for sec, chunks in body.items():
        done: set[tuple[str, str]] = set()
        for t, l in chunks:
            for m in MENTION.finditer(t):
                kind = "table" if m.group(1).lower().startswith("tab") else "figure"
                if (kind, m.group(2)) in shown and (kind, m.group(2)) not in done:
                    done.add((kind, m.group(2)))
                    fact(("section", sec), "refers_to", (kind, f"{doc[1][:40]} · {kind.title()} {m.group(2)}"), l, _short(t, 200))
            for label in refs:
                surname = label.split()[0]
                if len(surname) > 2 and ("reference", label) not in done and re.search(rf"\b{re.escape(surname)}\b\W{{0,3}}(?:et al|and|&|\(?\d{{4}})", t):
                    done.add(("reference", label))
                    fact(("section", sec), "cites", ("reference", label), l, _short(t, 200))
            for m in NUM_CITE.finditer(t) if numbered else ():
                label = numbered.get(m.group(1))
                if label and ("reference", label) not in done:
                    done.add(("reference", label))
                    fact(("section", sec), "cites", ("reference", label), l, _short(t, 200))
    for i, tbl in enumerate(fx.get("tables") or [], start=1):
        if isinstance(tbl, dict) and ("table", str(i)) not in seen:
            fact(doc, "has_table", ("table", f"{doc[1][:40]} · Table {i}"), tbl.get("loc", ""),
                 props={"rows": len(tbl.get("rows") or [])})
    return facts


def project_facts(fx: dict, project: str | None) -> list[dict]:
    if not project:
        return []
    return [{"src_type": "project", "src": project, "rel": "contains", "dst_type": "document",
             "dst": doc_label(fx), "file": fx["name"], "loc": "", "snippet": "", "props": {}, "origin": "rules"}]


def tidy_agent_facts(facts: list[dict], files: list[dict]) -> list[dict]:
    """Make the agent's links agree with Studio's names, so the same thing is one dot, not two."""
    names = {f["name"]: doc_label(f) for f in files if isinstance(f, dict) and f.get("name")}
    out = []
    for f in facts:
        f = dict(f)
        for side in ("src", "dst"):
            if f.get(f"{side}_type") == "document" and f.get(side) in names:
                f[side] = names[f[side]]
        rel = f.get("rel", "")
        if rel == "authored_by" and f.get("dst_type") == "concept":
            f["dst_type"] = "person"
        if rel == "has_revision" and f.get("src_type") == "drawing" and len(str(f.get("dst", ""))) <= 3:
            f["dst"] = f"{f['src']} rev {f['dst']}"
        if rel == "cites" and f.get("dst_type") in {"document", "concept"} and YEAR.search(str(f.get("dst", ""))):
            f["dst_type"], f["dst"] = "reference", ref_label(str(f["dst"]))
        out.append(f)
    return out


def project_name(source: str, inbox: Path, projects) -> str | None:
    """The name of the project a job's file belongs to (None for files outside any project)."""
    try:
        p = projects.get(projects.project_for_path(source))
    except Exception:
        return None
    return p["name"] if p and not p.get("builtin") else None


MARK = "graph-v3.done"   # v3: sections hold their figures, and point to what they mention and cite


def backfill(settings, graph, ledger, projects) -> int:
    """Once per install: add the new structure for files read before this version, and tidy old links."""
    mark = settings.state_dir / MARK
    if mark.exists():
        return 0
    n = 0
    for d in sorted(p for p in settings.outbox.iterdir() if p.is_dir() and not p.name.startswith(".")):
        res = d / "result.json"
        if not res.exists():
            continue
        try:
            result = json.loads(res.read_text())
        except (OSError, ValueError):
            continue
        if result.get("status") not in {None, "done"} or (result.get("review") or {}).get("decision") == "reject":
            continue
        graph.drop_rules_edges(d.name)  # the document structure is rebuilt below
        row = ledger.get_job(d.name)
        proj = project_name(row["source"], settings.inbox, projects) if row else None
        facts = []
        for fx in result.get("files") or []:
            if isinstance(fx, dict) and fx.get("name"):
                if doc_label(fx) != fx["name"]:  # older links named the document by its file name
                    graph.merge(node_id("document", fx["name"]), "document", doc_label(fx))
                facts += document_facts(fx) + project_facts(fx, proj)
        n += graph.add_facts(facts, job_id=d.name)
    graph.tidy()
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    mark.write_text("1")
    return n
