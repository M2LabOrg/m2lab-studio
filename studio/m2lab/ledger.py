"""Job ledger: one small SQLite file shared by the watcher and the web UI.

Tables
  jobs       one row per processed file or folder ("package")
  events     the live trace: plan updates, tool calls, findings, status changes
  decisions  human-in-the-loop answers written by the UI, consumed by the worker

Stdlib only: imported by the Flask app.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

# Plain-language status shown in the UI, keyed by internal status.
STATUS_TEXT = {
    "queued": "Waiting its turn",
    "extracting": "Reading the file",
    "checking": "Checking for sensitive data",
    "planning": "Planning the forecast",
    "thinking": "Agent is analysing it",
    "forecasting": "Running the forecast",
    "needs_review": "Waiting for your review",
    "publishing": "Saving results and linking to the knowledge graph",
    "done": "Done",
    "rejected": "Rejected by you, nothing was published",
    "skipped": "Skipped",
    "failed": "Something went wrong",
    "stopping": "Stopping…",
    "cancelled": "Stopped by you, nothing was published",
}

# A job can be stopped while it runs: the worker checks at every status change and event.
# Not "publishing": results are already being written by then (expense rows, search index, graph),
# so stopping there would leave them in place while the job said nothing was published.
STOPPABLE = {"queued", "extracting", "checking", "planning", "thinking", "forecasting"}
FINAL = {"done", "rejected", "skipped", "failed", "cancelled"}
# Still being worked on: the file must not be moved yet.
BUSY = STOPPABLE | {"publishing", "stopping"}


class JobCancelled(BaseException):
    """Raised inside the worker when the person pressed Stop.

    A BaseException, so the pipeline's "keep going on errors" handlers don't swallow it.
    """

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    source        TEXT NOT NULL,
    name          TEXT NOT NULL,
    fingerprint   TEXT,
    status        TEXT NOT NULL,
    status_detail TEXT,
    doc_types     TEXT DEFAULT '[]',
    summary       TEXT DEFAULT '',
    counts        TEXT DEFAULT '{}',
    review        TEXT,
    mode          TEXT DEFAULT '',
    recipe        TEXT
);
CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id  TEXT NOT NULL,
    ts      REAL NOT NULL,
    kind    TEXT NOT NULL,
    title   TEXT NOT NULL,
    detail  TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_job ON events(job_id, id);
CREATE TABLE IF NOT EXISTS decisions (
    job_id     TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    decision   TEXT NOT NULL,
    consumed   INTEGER DEFAULT 0
);
"""


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._watched: set[str] = set()
        with self._conn() as c:
            c.executescript(_SCHEMA)

    # ── stopping a run ──────────────────────────────────────────────────────
    def watch(self, job_id: str, on: bool = True) -> None:
        """The worker marks the job it runs, so Stop can interrupt it at the next step."""
        (self._watched.add if on else self._watched.discard)(job_id)

    def _check_stop(self, job_id: str) -> None:
        if job_id not in self._watched:
            return
        with self._conn() as c:
            row = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row and row["status"] in {"stopping", "cancelled"}:
            raise JobCancelled(job_id)

    def request_stop(self, job_id: str) -> str | None:
        """Stop a queued or running job. Returns the new status, or None if it can't be stopped."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] not in STOPPABLE:
                return None
            new = "cancelled" if row["status"] == "queued" else "stopping"
            c.execute("UPDATE jobs SET status=?, status_detail=?, updated_at=? WHERE id=?",
                      (new, "", time.time(), job_id))
        self.event(job_id, "status", STATUS_TEXT[new], {"status": new})
        return new

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ── jobs ────────────────────────────────────────────────────────────────
    def create_job(self, job_id: str, source: str, name: str, fingerprint: str, mode: str = "") -> None:
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO jobs(id, created_at, updated_at, source, name, fingerprint, status, mode)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (job_id, now, now, source, name, fingerprint, "queued", mode),
            )
        self.event(job_id, "status", STATUS_TEXT["queued"], {"status": "queued"})

    def seen_fingerprint(self, fingerprint: str, folder: str | None = None) -> str | None:
        """The latest finished or running job for these exact files.

        With ``folder``, only a job whose files sat in that same folder counts: the same file added
        to a project (another folder) is new work there, not a duplicate of the one in the inbox.
        """
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, source FROM jobs WHERE fingerprint=? AND status NOT IN ('failed', 'cancelled') "
                "ORDER BY created_at DESC",
                (fingerprint,),
            ).fetchall()
        for row in rows:
            if folder is None or str(Path(row["source"]).parent) == str(folder):
                return row["id"]
        return None

    def set_status(self, job_id: str, status: str, detail: str = "") -> None:
        if status not in FINAL:
            self._check_stop(job_id)
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE jobs SET status=?, status_detail=?, updated_at=? WHERE id=?",
                (status, detail, time.time(), job_id),
            )
        self.event(job_id, "status", STATUS_TEXT.get(status, status), {"status": status, "detail": detail})

    def update(self, job_id: str, **fields: Any) -> None:
        allowed = {"doc_types", "summary", "counts", "review", "mode", "name", "recipe"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k}=?")
            vals.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
        if not sets:
            return
        vals += [time.time(), job_id]
        with self._lock, self._conn() as c:  # column names come from `allowed` above
            c.execute(f"UPDATE jobs SET {', '.join(sets)}, updated_at=? WHERE id=?", vals)  # nosec B608

    def relocate(self, old_source: str, new_source: str, old_fp: str | None, new_fp: str | None) -> int:
        """A file moved inside the inbox (into or out of a project): point its jobs at the new place.

        The new fingerprint is recorded too, so the watcher sees the moved file as already processed."""
        with self._lock, self._conn() as c:
            n = c.execute("UPDATE jobs SET source=? WHERE source=?", (new_source, old_source)).rowcount
            if old_fp and new_fp and old_fp != new_fp:
                c.execute("UPDATE jobs SET fingerprint=? WHERE source=? AND fingerprint=?", (new_fp, new_source, old_fp))
        return n

    def get_job(self, job_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job_dict(row) if row else None

    def list_jobs(self, limit: int = 100) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [_job_dict(r) for r in rows]

    def jobs_with_status(self, status: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs WHERE status=? ORDER BY created_at", (status,)).fetchall()
        return [_job_dict(r) for r in rows]

    # ── events (live trace) ─────────────────────────────────────────────────
    def event(self, job_id: str, kind: str, title: str, detail: dict | None = None) -> None:
        if kind != "status":
            self._check_stop(job_id)
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO events(job_id, ts, kind, title, detail) VALUES (?,?,?,?,?)",
                (job_id, time.time(), kind, title[:500], json.dumps(detail or {}, default=str)[:20000]),
            )

    def events(self, job_id: str, after_id: int = 0) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM events WHERE job_id=? AND id>? ORDER BY id", (job_id, after_id)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"] or "{}")
            out.append(d)
        return out

    # ── human-in-the-loop decisions ─────────────────────────────────────────
    def put_decision(self, job_id: str, decision: dict) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO decisions(job_id, created_at, decision, consumed) VALUES (?,?,?,0)",
                (job_id, time.time(), json.dumps(decision)),
            )

    def pending_decisions(self) -> list[tuple[str, dict]]:
        with self._conn() as c:
            rows = c.execute("SELECT job_id, decision FROM decisions WHERE consumed=0").fetchall()
        return [(r["job_id"], json.loads(r["decision"])) for r in rows]

    def consume_decision(self, job_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE decisions SET consumed=1 WHERE job_id=?", (job_id,))

    def stats(self) -> dict:
        with self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}


def _job_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    for k in ("doc_types", "counts", "review", "recipe"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except (TypeError, json.JSONDecodeError):
                pass
    d["status_text"] = STATUS_TEXT.get(d["status"], d["status"])
    return d
