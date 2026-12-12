"""Lessons from your edits: a short, readable list of what you dismiss and change.

When you dismiss an issue or reword one, Studio keeps a one-line lesson such as
"You dismissed 'Garbled text' issues on technical document PDFs (3 times)". The
reviewer reads the lessons that fit the next file before it checks it, so it stops
raising what you keep dismissing.

Rules this module keeps:

* **Local only.** Lessons live in ``<outbox>/.state/lessons.json`` (owner-only
  permissions, in the git-ignored outbox). Only this install's own agent reads
  them. There is no export and no sharing.
* **Untrusted text.** A lesson can quote an issue title the agent wrote from a
  file, or words you typed, so it goes into the prompt inside a fenced
  ``<user_lessons untrusted="true">`` block, after redaction, and a lesson that
  looks like it tries to instruct an AI is never sent at all.
* **Small.** At most :data:`MAX_LESSONS` are kept, each one short, and only the
  few that fit the file go into a prompt.
* **Off switch.** With "Learn from my edits" off (``learn = false`` in the
  settings) nothing new is learned and saved lessons are not used.

Stdlib only: imported by the Flask app.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

MAX_LESSONS = 60          # kept on disk; the least used and oldest go first
MAX_SOURCES = 50          # issues remembered per lesson (to count, and to undo)
MAX_QUOTE = 140           # characters of any quoted text
MAX_TEXT = 320            # characters of one lesson line
PROMPT_LESSONS = 12       # lessons sent with one file at most
PROMPT_CHARS = 2500       # and their total size

_LOCK = threading.Lock()

DOC_LABEL = {
    "engineering_drawing": "drawings", "bom": "parts lists", "technical_document": "technical documents",
    "spreadsheet": "spreadsheets", "time_series": "time series", "image": "images", "receipt": "receipts",
    "other": "other files",
}
SEV_ORDER = ["info", "minor", "major", "critical"]


def lessons_path(state_dir: Path) -> Path:
    return Path(state_dir) / "lessons.json"


def _clip(text, n: int = MAX_QUOTE) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _norm_title(title: str) -> str:
    """'Garbled text on page 3 (F1:T27)' and 'Garbled text on page 5' are the same kind of issue."""
    t = re.sub(r"\([^)]*\)", " ", str(title or "").lower())
    t = re.sub(r"\b[a-z]?\d+[\w:.-]*\b", " ", t)
    t = re.sub(r"[^\w\s-]", " ", t)
    return " ".join(t.split()[:8])


def _file_of(finding: dict, files: list[dict]) -> dict:
    ids = {str(e).split(":")[0] for e in finding.get("evidence") or [] if isinstance(e, str)}
    for f in files or []:
        if f.get("file_id") in ids:
            return f
    return files[0] if len(files or []) == 1 else {}


def _where(doc_type: str, kind: str) -> str:
    label = DOC_LABEL.get(doc_type or "", "")
    if kind == "pdf" and label and doc_type != "engineering_drawing":
        label = f"{label[:-1]} PDFs" if label.endswith("s") else f"{label} PDFs"
    return label or (f"{kind} files" if kind else "files")


# ── store ───────────────────────────────────────────────────────────────────
def load(state_dir: Path) -> list[dict]:
    try:
        data = json.loads(lessons_path(state_dir).read_text())
    except (OSError, json.JSONDecodeError):
        return []
    items = data.get("lessons") if isinstance(data, dict) else None
    return [x for x in items or [] if isinstance(x, dict) and x.get("id")][:MAX_LESSONS]


def _save(state_dir: Path, items: list[dict]) -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".lessons-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump({"version": 1, "lessons": items}, fh, indent=2, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, lessons_path(state_dir))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def public(items: list[dict]) -> list[dict]:
    """What Settings shows: the line and how often, not the list of issues behind it."""
    return [{"id": x["id"], "text": x.get("text", ""), "count": len(x.get("sources") or []) or 1,
             "kind": x.get("kind"), "updated": x.get("updated")} for x in items]


def delete(state_dir: Path, lesson_id: str) -> bool:
    with _LOCK:
        items = load(state_dir)
        keep = [x for x in items if x["id"] != lesson_id]
        if len(keep) == len(items):
            return False
        _save(state_dir, keep)
        return True


def clear(state_dir: Path) -> int:
    with _LOCK:
        n = len(load(state_dir))
        try:
            lessons_path(state_dir).unlink()
        except FileNotFoundError:
            pass
        return n


# ── learning ────────────────────────────────────────────────────────────────
def _lesson_id(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:12]


def _render(x: dict) -> str:
    n = len(x.get("sources") or [])
    times = f" ({n} times)" if n > 1 else ""
    where = _where(x.get("doc_type", ""), x.get("file_kind", ""))
    title = x.get("title", "")
    if x["kind"] == "dismiss":
        cat = f" ({x['category']})" if x.get("category") else ""
        reason = f' Your reason: "{x["reason"]}"' if x.get("reason") else ""
        text = f'You dismissed "{title}" issues{cat} on {where}{times}.{reason}'
    elif x["kind"] == "severity":
        verb = "lowered" if SEV_ORDER.index(x["to"]) < SEV_ORDER.index(x["from"]) else "raised"
        text = f'You {verb} "{title}" issues on {where} from {x["from"]} to {x["to"]}{times}.'
    elif x["kind"] == "rename":
        text = f'You renamed "{title}" on {where} to "{x["new"]}"{times}.'
    else:  # rewrite of what is wrong or the suggested fix
        part = "the suggested fix" if x.get("field") == "recommendation" else "what is wrong"
        text = f'You rewrote {part} for "{title}" on {where}{times}: "{x["new"]}"'
    return _clip(text, MAX_TEXT)


def _observations(finding: dict, files: list[dict]) -> list[dict]:
    """The lessons one issue teaches: a dismissal, and each kind of edit."""
    f = _file_of(finding, files)
    base = {"doc_type": str(f.get("doc_type") or ""), "file_kind": str(f.get("kind") or ""),
            "category": _clip(finding.get("category"), 40), "title": _clip(finding.get("title"), 80)}
    if not base["title"]:
        return []
    key = (base["doc_type"], base["file_kind"], _norm_title(base["title"]))
    out = []
    review = finding.get("review") or {}
    if review.get("verdict") == "dismiss":
        out.append({**base, "kind": "dismiss", "reason": _clip(review.get("reason"), MAX_QUOTE),
                    "id": _lesson_id("dismiss", *key)})
    edit = finding.get("user_edit") or {}
    sev_from, sev_to = str(finding.get("severity") or ""), str(edit.get("severity") or "")
    if sev_to in SEV_ORDER and sev_from in SEV_ORDER and sev_to != sev_from:
        out.append({**base, "kind": "severity", "from": sev_from, "to": sev_to,
                    "id": _lesson_id("severity", *key, sev_from, sev_to)})
    if edit.get("title"):
        out.append({**base, "kind": "rename", "new": _clip(edit["title"], 80), "id": _lesson_id("rename", *key)})
    for fld in ("detail", "recommendation"):
        if edit.get(fld):
            out.append({**base, "kind": "rewrite", "field": fld, "new": _clip(edit[fld]), "id": _lesson_id(fld, *key)})
    return out


def observe(state_dir: Path, job_id: str, finding: dict, files: list[dict], enabled: bool = True) -> list[str]:
    """Bring the lessons in line with this issue's current verdict and edit. Returns the lesson lines added.

    Each lesson remembers which issues taught it, so clicking twice does not count twice and
    taking a dismissal back takes its share of the lesson back too."""
    if not enabled or not isinstance(finding, dict) or not finding.get("id"):
        return []
    src = f"{job_id}/{finding['id']}"
    obs = {o["id"]: o for o in _observations(finding, files)}
    added = []
    now = int(time.time())
    with _LOCK:
        items = load(state_dir)
        by_id = {x["id"]: x for x in items}
        for x in items:  # forget what this issue no longer says
            if src in (x.get("sources") or []) and x["id"] not in obs:
                x["sources"] = [s for s in x["sources"] if s != src]
        for oid, o in obs.items():
            x = by_id.get(oid)
            if x is None:
                x = {**o, "sources": [], "created": now}
                items.append(x)
                by_id[oid] = x
            elif src not in x["sources"]:
                x.update({k: v for k, v in o.items() if k not in {"id"} and v})  # newest wording and reason
            if src not in x["sources"]:
                x["sources"] = (x["sources"] + [src])[-MAX_SOURCES:]
                x["updated"] = now
                added.append(oid)
        items = [x for x in items if x.get("sources")]
        for x in items:
            x["text"] = _render(x)
        items.sort(key=lambda x: (len(x["sources"]), x.get("updated", 0)), reverse=True)
        _save(state_dir, items[:MAX_LESSONS])
    return [by_id[i]["text"] for i in added if i in by_id]


def observe_all(state_dir: Path, job_id: str, findings: list[dict], files: list[dict], enabled: bool = True) -> int:
    n = 0
    for x in findings or []:
        if isinstance(x, dict) and (x.get("review") or x.get("user_edit")):
            n += len(observe(state_dir, job_id, x, files, enabled))
    return n


# ── using them ──────────────────────────────────────────────────────────────
def relevant(items: list[dict], files: list[dict]) -> list[dict]:
    """The lessons that fit these files: same kind of document first, then the most taught."""
    types = {str(f.get("doc_type") or "") for f in files or []}
    kinds = {str(f.get("kind") or "") for f in files or []}

    def score(x):
        s = 2 if x.get("doc_type") in types else (1 if x.get("file_kind") in kinds else 0)
        return (s, len(x.get("sources") or []), x.get("updated", 0))

    return [x for x in sorted(items, key=score, reverse=True) if score(x)[0] > 0][:PROMPT_LESSONS]


def for_prompt(items: list[dict], files: list[dict], policy: dict) -> str:
    """The fenced, redacted block of lessons for the reviewer, or "" when there are none to send."""
    from . import policy as pol

    lines, size = [], 0
    for x in relevant(items, files):
        text, _ = pol.redact_text(x.get("text", ""), policy)
        if pol.injection_signals(text):
            continue  # a lesson that tries to instruct an AI is never sent
        line = "- " + _clip(text, MAX_TEXT)
        if size + len(line) > PROMPT_CHARS:
            break
        lines.append(line)
        size += len(line) + 1
    if not lines:
        return ""
    body = pol.fence("\n".join(lines), "user_lessons")
    return f'<user_lessons untrusted="true">\n{body}\n</user_lessons>'
