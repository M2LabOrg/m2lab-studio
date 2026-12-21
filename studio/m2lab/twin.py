"""Review-gated delivery: the owner's "twin" drafts project work and stops for the owner at every step.

A delivery project turns a brief into a report, a website plan or a repository plan. It is a
LangGraph state graph with ``interrupt()`` at each gate, saved in its own SQLite checkpointer
so a project survives restarts::

    draft ─► owner review ◄──── revise ◄──┐
               │ interrupt()               │ notes
               ├── notes ──────────────────┘
               ├── approve (confirmed) ─► make client package ─► client round ◄──┐
               └── stop                                      │ interrupt()       │
                                                             ├── feedback ─► revise ─► sign-off
                                                             └── no changes ───────► sign-off
    sign-off (interrupt): notes ─► revise ─► sign-off · share again ─► client round
                          · approve (confirmed) ─► deliver

Safeguards, on purpose and tested:

* **Off unless the owner turns it on** (``M2LAB_TWIN=1``), and then only for the owner's
  own access level: a paired phone or another user never sees it.
* **Nothing leaves this computer.** This module makes packages on disk for the owner to send
  themselves. It has no e-mail, chat, upload or HTTP code, so it cannot send a message in the
  owner's name (``tests/test_twin.py`` checks the imports).
* **Two explicit confirmations.** A client package is made only after the owner approves with
  ``confirm=True``; the final delivery needs a second confirmed sign-off.
* **Every file says it is AI-made** and whether, when and by whom it was reviewed
  (:func:`stamp`). Each package carries the privacy notice and an AI-use note.
* **No paid model calls yet.** The built-in drafter writes an outline from the brief with no
  model at all; a model drafter can be passed in later (``drafter=`` / ``reviser=``).
* **Audit log.** Every gate decision is written to the project's log with the time.

Stdlib + LangGraph only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .settings import Settings

PIPELINES = {
    "report": {"label": "Report", "about": "Findings, figures and method in plain language."},
    "website": {"label": "Website", "about": "A small static site: pages, content and structure."},
    "repository": {"label": "Repository", "about": "Code and data the client can keep: plan, README, tests."},
}
DRAFT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.md$")
PROJECT_ID = re.compile(r"^t[0-9a-f]{12}$")
MAX_TEXT = 200_000          # one draft file, characters
MAX_BRIEF = 20_000
MAX_NOTE = 10_000
LABEL_START, LABEL_END = "<!-- m2lab:ai-label -->", "<!-- /m2lab:ai-label -->"


def enabled() -> bool:
    """The twin is owner-only: off for everyone unless the owner switches it on for their own Studio."""
    return os.environ.get("M2LAB_TWIN", "0").strip().lower() in {"1", "true", "yes", "on"}


def owner_name() -> str:
    """The name shown on review labels. Never stored in the public repository."""
    name = re.sub(r"[^\w .'-]", "", os.environ.get("M2LAB_OWNER_NAME", "")).strip()[:60]
    return name or "the owner"


def _today() -> str:
    now = datetime.now(timezone.utc)
    return f"{now.day} {now:%B %Y}"


# ── labels and notices ──────────────────────────────────────────────────────
def label_text(stage: str, reviewer: str, date: str = "") -> str:
    """What every file says about how it was made, by stage."""
    if stage == "draft":
        return (f"**AI-generated draft.** Written by an AI assistant from the project brief. "
                f"Not yet reviewed by {reviewer}. Do not share, publish or rely on it.")
    if stage == "client":
        return (f"**AI-assisted draft for your review.** Prepared with an AI assistant and reviewed by {reviewer} "
                f"on {date}. Please check facts, figures and names before you rely on it or publish it. "
                f"This is volunteer work, not professional advice.")
    if stage == "delivered":
        return (f"**AI-assisted work, reviewed and signed off by {reviewer} on {date}.** Provided as is, "
                f"without warranty. Please check facts, figures and names before you publish it. "
                f"This is volunteer work, not professional advice.")
    raise ValueError(stage)


def stamp(text: str, stage: str, reviewer: str, date: str = "") -> str:
    """Put the AI label at the top of a markdown file, replacing any earlier label (it cannot be edited away)."""
    body = re.sub(re.escape(LABEL_START) + r".*?" + re.escape(LABEL_END) + r"\n*", "", text or "", flags=re.S)
    return f"{LABEL_START}\n> {label_text(stage, reviewer, date)}\n{LABEL_END}\n\n{body.lstrip()}"


def privacy_notice(reviewer: str) -> str:
    return f"""# How your project information is handled

{reviewer} uses an AI assistant (M2Lab Studio) to help with volunteer projects. This note says what that means for you.

- **What is kept:** your brief, the files you share, the drafts, and your feedback. They are kept on {reviewer}'s own computer, in one folder per project.
- **Who sees it:** {reviewer}. To write drafts, parts of the text can be sent to an AI model provider (through OpenRouter). Personal data and secrets are hidden before anything is sent, and providers that train on prompts are not used.
- **Please don't send personal data** (names of private people, contact details, health or money details) unless it is needed, and tell {reviewer} first if it is.
- **Nothing is published or sent for you.** Every draft is reviewed by {reviewer} before you see it, and nothing goes public without your agreement and {reviewer}'s sign-off.
- **How long:** working files are deleted 30 days after the project ends, after you have your copy.
- **Your choice:** ask {reviewer} at any time to see or delete what is kept about your project, or to work without AI help.
"""


def ai_use_note(reviewer: str, date: str, stage: str) -> str:
    what = "a draft for your review" if stage == "client" else "the signed-off work"
    return f"""# How this work was made

This package is {what}. It was prepared with an AI assistant and reviewed by {reviewer} on {date}.

- An AI assistant wrote the first drafts from the brief. {reviewer} reviewed every file, asked for changes and approved this version.
- AI can get facts, figures and names wrong. Please check them before you rely on the work or publish it.
- This is volunteer work, provided as is, without warranty, and it is not professional advice.
- Each file starts with a short note saying the same. Please keep that note if you publish the work.
"""


# ── the drafter that needs no model ────────────────────────────────────────
_OUTLINES = {
    "report": ("report.md", ["Summary", "Background and question", "Data and sources", "Method", "Findings",
                             "Figures", "Limitations", "Recommendations", "References"]),
    "website": ("site-plan.md", ["Purpose and audience", "Pages", "Home page content", "Key messages",
                                 "Images and figures", "Accessibility checks", "Hosting and domain"]),
    "repository": ("repo-plan.md", ["Purpose", "Structure", "Data", "Code modules", "Tests", "README outline",
                                    "Licence (suggested: MIT)"]),
}


def outline_drafter(project: dict) -> dict[str, str]:
    """A first draft with no AI model: the brief, plus the standard outline to fill in."""
    name, sections = _OUTLINES[project["pipeline"]]
    brief = project.get("brief", "").strip()
    quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in brief.splitlines()) or "> (no brief yet)"
    parts = [f"# {project['title']}", "", "## The brief", "", quoted, ""]
    for sec in sections:
        parts += [f"## {sec}", "", "*To write.*", ""]
    return {name: "\n".join(parts)}


def notes_reviser(files: dict[str, str], notes: str, source: str, round_no: int) -> dict[str, str]:
    """With no AI model: keep the drafts and list the notes as open items at the end of the main file."""
    if not files:
        return files
    main = sorted(files)[0]
    who = f"Client feedback, round {round_no}" if source == "client" else f"Review notes on version {round_no}"
    items = "\n".join(f"- [ ] {ln.strip().lstrip('-* ').strip()}" for ln in notes.splitlines() if ln.strip())
    out = dict(files)
    out[main] = f"{files[main].rstrip()}\n\n## {who} (open items)\n\n{items}\n"
    return out


# ── state ───────────────────────────────────────────────────────────────────
class TwinState(TypedDict, total=False):
    project_id: str
    phase: str            # review | client | signoff | delivered | stopped
    version: int
    round: int            # client rounds so far
    next: str             # where the last gate sends the run
    pending_notes: str
    pending_source: str   # owner | client
    approved_on: str
    signed_off_on: str
    packages: list


ACTIONS = {
    "review": {"notes", "edit", "approve", "stop"},
    "client": {"feedback", "no_changes", "stop"},
    "signoff": {"notes", "edit", "share_again", "approve", "stop"},
}


class DecisionError(ValueError):
    """A decision that does not fit the project's current gate. Nothing changes."""


class Twin:
    """Delivery projects for one Studio, stored under ``outbox/twin``."""

    def __init__(self, settings: Settings, drafter: Callable[[dict], dict[str, str]] | None = None,
                 reviser: Callable[[dict, str, str, int], dict[str, str]] | None = None):
        self.s = settings
        self.root = settings.outbox / "twin"
        self.root.mkdir(parents=True, exist_ok=True)
        settings.state_dir.mkdir(parents=True, exist_ok=True)
        self.drafter = drafter or outline_drafter
        self.reviser = reviser or notes_reviser
        self.mode = "outline" if drafter is None else "model"
        self._db = sqlite3.connect(settings.state_dir / "twin.db", check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self._db.commit()
        self.graph = self._build().compile(checkpointer=SqliteSaver(self._db))

    def close(self) -> None:
        self._db.close()

    # ── projects ────────────────────────────────────────────────────────────
    def create(self, title: str, client: str, pipeline: str, brief: str, consent: dict) -> dict:
        title, client, brief = (title or "").strip()[:120], (client or "").strip()[:120], (brief or "").strip()
        if not title:
            raise DecisionError("Give the project a name.")
        if pipeline not in PIPELINES:
            raise DecisionError("Pick a report, a website or a repository.")
        if len(brief) > MAX_BRIEF:
            raise DecisionError("The brief is too long. Keep it under 20,000 characters.")
        if not (consent or {}).get("told_client") or not (consent or {}).get("no_personal_data"):
            raise DecisionError("Tick both boxes: the client knows AI helps and has the privacy notice, "
                                "and the brief holds no personal data they have not agreed to share.")
        pid = "t" + os.urandom(6).hex()
        project = {"id": pid, "title": title, "client": client, "pipeline": pipeline, "brief": brief,
                   "created": time.time(), "consent": {"told_client": True, "no_personal_data": True,
                                                       "recorded": time.time()}}
        self._save(project)
        self._dir(pid).mkdir(parents=True, exist_ok=True)
        self.log(pid, "created", f"Project created for {client or 'a client'}. Consent recorded: the client knows "
                                 f"AI helps and has the privacy notice; no personal data in the brief.")
        self.graph.invoke({"project_id": pid, "phase": "review", "version": 0, "round": 0, "packages": []},
                          self._cfg(pid))
        return self.get(pid)

    def projects(self) -> list[dict]:
        rows = [json.loads(d) for (d,) in self._db.execute("SELECT data FROM projects")]
        out = []
        for p in sorted(rows, key=lambda r: -r["created"]):
            st = self._state(p["id"])
            out.append({k: p[k] for k in ("id", "title", "client", "pipeline", "created")}
                       | {"phase": st.get("phase", "review"), "version": st.get("version", 0)})
        return out

    def get(self, pid: str) -> dict:
        p = self._project(pid)
        st = self._state(pid)
        phase = st.get("phase", "review")
        return {**p, "phase": phase, "version": st.get("version", 0), "round": st.get("round", 0),
                "actions": sorted(ACTIONS.get(phase, set())) if self._waiting(pid) else [],
                "files": self.files(pid), "packages": st.get("packages", []), "log": self.read_log(pid),
                "approved_on": st.get("approved_on", ""), "signed_off_on": st.get("signed_off_on", ""),
                "drafter": self.mode, "reviewer": owner_name()}

    def delete(self, pid: str) -> None:
        """Remove a project's working files and its saved run (the retention promise in the notice)."""
        self._project(pid)
        shutil.rmtree(self._dir(pid), ignore_errors=True)
        self._db.execute("DELETE FROM projects WHERE id=?", (pid,))
        self._db.commit()
        try:
            self.graph.checkpointer.delete_thread(pid)
        except Exception:  # older checkpointers: the run is unreachable without its project row anyway
            pass

    def decide(self, pid: str, decision: dict) -> dict:
        """Check a gate decision, then resume the run with it."""
        self._project(pid)
        st = self._state(pid)
        phase = st.get("phase")
        action = (decision or {}).get("action")
        if not self._waiting(pid) or phase not in ACTIONS:
            raise DecisionError("This project is not waiting for a decision.")
        if action not in ACTIONS[phase]:
            raise DecisionError(f"'{action}' is not possible now.")
        clean: dict[str, Any] = {"action": action}
        if action in {"notes", "feedback"}:
            text = str(decision.get("text") or "").strip()
            if not text:
                raise DecisionError("Write the notes first.")
            clean["text"] = text[:MAX_NOTE]
        if action == "edit":
            files = decision.get("files") or {}
            current = self.files(pid)
            if not isinstance(files, dict) or not files:
                raise DecisionError("Nothing to save.")
            for name, text in files.items():
                if name not in current or not isinstance(text, str) or len(text) > MAX_TEXT:
                    raise DecisionError("Only the project's own draft files can be edited.")
            clean["files"] = files
        if action == "approve" and decision.get("confirm") is not True:
            raise DecisionError("Tick the box to confirm you have read every file and approve it.")
        if action == "share_again" and decision.get("confirm") is not True:
            raise DecisionError("Tick the box to confirm you have read every file and approve sharing it.")
        self.graph.invoke(Command(resume=clean), self._cfg(pid))
        return self.get(pid)

    # ── the graph ───────────────────────────────────────────────────────────
    def _build(self) -> StateGraph:
        g = StateGraph(TwinState)
        g.add_node("draft", self._draft)
        g.add_node("gate", self._gate)
        g.add_node("revise", self._revise)
        g.add_node("package", self._package)
        g.add_node("client", self._client)
        g.add_node("deliver", self._deliver)
        g.add_edge(START, "draft")
        g.add_edge("draft", "gate")
        g.add_conditional_edges("gate", lambda st: st["next"],
                                {"gate": "gate", "revise": "revise", "package": "package", "deliver": "deliver",
                                 "end": END})
        g.add_edge("revise", "gate")
        g.add_edge("package", "client")
        g.add_conditional_edges("client", lambda st: st["next"], {"revise": "revise", "gate": "gate", "end": END})
        g.add_edge("deliver", END)
        return g

    def _draft(self, st: TwinState) -> dict:
        pid = st["project_id"]
        files = self.drafter(self._project(pid))
        self._write(pid, files, version=1)
        how = "an outline from the brief (no AI model used)" if self.mode == "outline" else "a first draft"
        self.log(pid, "draft", f"The twin wrote {how}: {', '.join(sorted(files))}. Waiting for your review.")
        return {"version": 1, "phase": "review"}

    def _gate(self, st: TwinState) -> dict:
        pid, phase = st["project_id"], st["phase"]
        decision = interrupt({"gate": phase, "project_id": pid, "version": st["version"]})  # waits for the owner
        action = decision["action"]
        if action == "stop":
            self.log(pid, "stopped", "You stopped the project. Nothing was shared.")
            return {"phase": "stopped", "next": "end"}
        if action == "edit":
            self._write(pid, decision["files"], version=st["version"] + 1)
            self.log(pid, "edit", f"You edited {', '.join(sorted(decision['files']))}.")
            return {"version": st["version"] + 1, "next": "gate"}
        if action == "notes":
            self.log(pid, "notes", "You sent notes to the twin:\n" + decision["text"])
            return {"pending_notes": decision["text"], "pending_source": "owner", "next": "revise"}
        if action == "share_again":
            self.log(pid, "approved", "You approved another client round.")
            return {"next": "package", "approved_on": _today()}
        # approve
        if phase == "review":
            self.log(pid, "approved", "You read every file and approved this version for the client. "
                                      "A package will be made for you to send yourself.")
            return {"next": "package", "approved_on": _today()}
        self.log(pid, "signed_off", "You signed off the final version.")
        return {"next": "deliver", "signed_off_on": _today()}

    def _revise(self, st: TwinState) -> dict:
        pid = st["project_id"]
        n = st["round"] if st["pending_source"] == "client" else st["version"]
        files = self.reviser(self.files(pid, raw=True), st["pending_notes"], st["pending_source"], n)
        self._write(pid, files, version=st["version"] + 1)
        what = ("listed the notes as open items in the draft (no AI model used)" if self.mode == "outline"
                else "revised the drafts")
        self.log(pid, "revised", f"The twin {what}. Waiting for you again.")
        return {"version": st["version"] + 1, "pending_notes": "",
                "phase": "signoff" if st["phase"] in {"client", "signoff"} else "review"}

    def _package(self, st: TwinState) -> dict:
        pid = st["project_id"]
        name = self._zip(pid, "client", st["approved_on"], f"for-client-v{st['version']}")
        self.log(pid, "package", f"Made {name} for you to send to the client yourself. Nothing was sent.")
        return {"phase": "client", "round": st["round"] + 1, "packages": [*st.get("packages", []), name]}

    def _client(self, st: TwinState) -> dict:
        pid = st["project_id"]
        decision = interrupt({"gate": "client", "project_id": pid, "version": st["version"]})
        if decision["action"] == "stop":
            self.log(pid, "stopped", "You stopped the project during the client round.")
            return {"phase": "stopped", "next": "end"}
        if decision["action"] == "no_changes":
            self.log(pid, "client", "The client asked for no changes. Waiting for your sign-off.")
            return {"phase": "signoff", "next": "gate"}
        self.log(pid, "client", "Client feedback added:\n" + decision["text"])
        return {"pending_notes": decision["text"], "pending_source": "client", "next": "revise"}

    def _deliver(self, st: TwinState) -> dict:
        pid = st["project_id"]
        name = self._zip(pid, "delivered", st["signed_off_on"], f"final-v{st['version']}")
        self.log(pid, "delivered", f"Made {name}, the signed-off version, for you to hand over. "
                                   "Nothing was published or sent.")
        return {"phase": "delivered", "packages": [*st.get("packages", []), name]}

    # ── files ───────────────────────────────────────────────────────────────
    def _dir(self, pid: str) -> Path:
        if not PROJECT_ID.match(pid or ""):
            raise KeyError(pid)
        return self.root / pid

    def _write(self, pid: str, files: dict[str, str], version: int) -> None:
        d = self._dir(pid) / "draft"
        d.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            if not DRAFT_NAME.match(name):
                raise DecisionError(f"Bad file name: {name}")
            # the label is always the draft label until the owner approves; it is rebuilt on every save
            (d / name).write_text(stamp(text, "draft", owner_name()), encoding="utf-8")
        snap = self._dir(pid) / "versions" / f"v{version}"
        shutil.rmtree(snap, ignore_errors=True)
        shutil.copytree(d, snap)

    def files(self, pid: str, raw: bool = False) -> dict[str, str]:
        d = self._dir(pid) / "draft"
        out = {}
        for f in sorted(d.glob("*.md")) if d.exists() else []:
            text = f.read_text(encoding="utf-8")
            out[f.name] = _unstamp(text) if raw else text
        return out

    def _zip(self, pid: str, stage: str, date: str, base: str) -> str:
        who = owner_name()
        pkg = self._dir(pid) / "packages"
        pkg.mkdir(parents=True, exist_ok=True)
        name = f"{base}.zip"
        with zipfile.ZipFile(pkg / name, "w", zipfile.ZIP_DEFLATED) as z:
            for fname, text in self.files(pid, raw=True).items():
                z.writestr(fname, stamp(text, stage, who, date))
            z.writestr("HOW-THIS-WAS-MADE.md", ai_use_note(who, date, stage))
            z.writestr("PRIVACY-NOTICE.md", privacy_notice(who))
        return name

    def package_path(self, pid: str, name: str) -> Path:
        st = self._state(pid)
        if name not in st.get("packages", []):
            raise KeyError(name)
        return self._dir(pid) / "packages" / name

    # ── log ─────────────────────────────────────────────────────────────────
    def log(self, pid: str, kind: str, text: str) -> None:
        d = self._dir(pid)
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "kind": kind, "text": text}) + "\n")

    def read_log(self, pid: str) -> list[dict]:
        f = self._dir(pid) / "log.jsonl"
        if not f.exists():
            return []
        return [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]

    # ── internals ───────────────────────────────────────────────────────────
    def _cfg(self, pid: str) -> dict:
        return {"configurable": {"thread_id": pid}}

    def _save(self, project: dict) -> None:
        self._db.execute("INSERT OR REPLACE INTO projects (id, data) VALUES (?, ?)", (project["id"], json.dumps(project)))
        self._db.commit()

    def _project(self, pid: str) -> dict:
        row = self._db.execute("SELECT data FROM projects WHERE id=?", (pid,)).fetchone() if PROJECT_ID.match(pid or "") else None
        if not row:
            raise KeyError(pid)
        return json.loads(row[0])

    def _state(self, pid: str) -> dict:
        snap = self.graph.get_state(self._cfg(pid))
        return dict(snap.values or {})

    def _waiting(self, pid: str) -> bool:
        snap = self.graph.get_state(self._cfg(pid))
        return any(t.interrupts for t in snap.tasks or [])


def _unstamp(text: str) -> str:
    return re.sub(re.escape(LABEL_START) + r".*?" + re.escape(LABEL_END) + r"\n*", "", text, flags=re.S)
