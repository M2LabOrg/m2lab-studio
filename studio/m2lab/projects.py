"""Projects, their chats and chat history.

A project is a folder inside the inbox plus the conversations about it.
Files dropped in ``inbox/<folder>/`` belong to the project, its chats only
look at those files, and the folder's privacy rules apply to its chats too.
The built-in "All files" project is the whole inbox.

History is stored on this computer only (``outbox/.state/projects.db``).
Each project chooses whether new chats are saved, any chat can be made
temporary, and chats can be deleted one by one or all at once.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from .paths import inside
from .watcher import PROJECT_MARKER, is_project_folder

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    folder       TEXT NOT NULL UNIQUE,
    keep_history INTEGER NOT NULL DEFAULT 1,
    created_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    title       TEXT NOT NULL,
    saved       INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chats_project ON chats(project_id, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id  TEXT NOT NULL,
    ts       REAL NOT NULL,
    role     TEXT NOT NULL,
    text     TEXT NOT NULL,
    extra    TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
"""

ALL = "all"  # the built-in project: the whole inbox
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
FOLDER = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
OUTSIDE = "Project folders live inside the inbox."
MAX_MESSAGES = 400  # per chat; older messages are dropped


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:48]
    return s or "project"


class Projects:
    def __init__(self, path: Path, inbox: Path):
        self.path = Path(path)
        self.inbox = Path(inbox)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)
            if not c.execute("SELECT 1 FROM projects WHERE id=?", (ALL,)).fetchone():
                c.execute("INSERT INTO projects VALUES (?,?,?,?,?)", (ALL, "All files", "", 1, time.time()))

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ── projects ────────────────────────────────────────────────────────────
    def list(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("""SELECT p.*, (SELECT COUNT(*) FROM chats WHERE project_id=p.id AND saved=1) AS chats
                                FROM projects p ORDER BY p.id != 'all', p.created_at""").fetchall()
        return [self._pdict(r) for r in rows]

    def get(self, pid: str) -> dict | None:
        if not ID.fullmatch(pid or ""):
            return None
        with self._conn() as c:
            r = c.execute("SELECT *, 0 AS chats FROM projects WHERE id=?", (pid,)).fetchone()
        return self._pdict(r) if r else None

    def _pdict(self, r) -> dict:
        d = dict(r)
        d["keep_history"] = bool(d["keep_history"])
        d["builtin"] = d["id"] == ALL
        return d

    def create(self, name: str, keep_history: bool = True) -> dict:
        name = " ".join(str(name or "").split())[:80]
        if not name:
            raise ValueError("Give the project a name.")
        base = slug(name)
        def taken(c: sqlite3.Connection, folder: str) -> bool:
            if folder == ALL or c.execute("SELECT 1 FROM projects WHERE folder=? OR id=?", (folder, folder)).fetchone():
                return True
            # a file or folder someone dropped with this name is not turned into a project (a folder left
            # behind by a deleted project, with its marker, is taken back)
            here = inside(self.inbox, folder)
            return (here.exists() or here.is_symlink()) and not is_project_folder(here)

        with self._lock, self._conn() as c:
            folder, n = base, 2
            while taken(c, folder):
                folder, n = f"{base}-{n}", n + 1
            c.execute("INSERT INTO projects VALUES (?,?,?,?,?)", (folder, name, folder, int(bool(keep_history)), time.time()))
        d = self.folder_path(folder)
        d.mkdir(parents=True, exist_ok=True)
        (d / PROJECT_MARKER).write_text("This folder is an M2Lab Studio project: each file or folder in it is processed on its own.\n")
        return self.get(folder)

    def update(self, pid: str, name: str | None = None, keep_history: bool | None = None) -> dict | None:
        p = self.get(pid)
        if not p:
            return None
        with self._conn() as c:
            if name is not None and " ".join(str(name).split()) and not p["builtin"]:
                c.execute("UPDATE projects SET name=? WHERE id=?", (" ".join(str(name).split())[:80], pid))
            if keep_history is not None:
                c.execute("UPDATE projects SET keep_history=? WHERE id=?", (int(bool(keep_history)), pid))
        return self.get(pid)

    def delete(self, pid: str) -> bool:
        """Forget a project and its chats. Its folder and files are left alone."""
        p = self.get(pid)
        if not p or p["builtin"]:
            return False
        self.clear_history(pid)
        with self._conn() as c:
            c.execute("DELETE FROM projects WHERE id=?", (pid,))
        return True

    def folder_path(self, folder: str) -> Path:
        """The project's folder: a plain name directly inside the inbox, never a path or a link out of it."""
        if folder and not FOLDER.fullmatch(folder):
            raise ValueError(OUTSIDE)
        root = os.path.realpath(self.inbox)
        if not folder:
            return Path(root)
        p = os.path.realpath(os.path.join(root, folder))
        if not p.startswith(root.rstrip(os.sep) + os.sep):
            raise ValueError(OUTSIDE)
        return Path(p)

    def project_for_path(self, path: str | Path) -> str:
        """Which project a file in the inbox belongs to (the first folder that matches)."""
        return self.projects_for_paths([path])[0]

    def projects_for_paths(self, paths: list) -> list[str]:
        """``project_for_path`` for many files at once: one query, one look at the inbox."""
        with self._conn() as c:
            by_folder = {r["folder"]: r["id"] for r in c.execute("SELECT id, folder FROM projects WHERE folder != ''")}
        inbox = self.inbox.resolve()
        out = []
        for path in paths:
            try:
                rel = Path(path).resolve().relative_to(inbox)
            except (ValueError, OSError):
                out.append(ALL)
                continue
            out.append(by_folder.get(rel.parts[0], ALL) if len(rel.parts) > 1 else ALL)
        return out

    def move_entry(self, src: str | Path, pid: str) -> Path:
        """Move a dropped file (or dropped folder) into a project's folder, or back to the inbox for "all".

        Only the file moves: nothing is deleted, and the job's results stay where they are. The entry must be
        directly inside the inbox or directly inside a project folder (that is what one drop is), never a link,
        and a name already taken in the target gets a number added.
        """
        p = self.get(pid)
        if not p:
            raise ValueError("No such project.")
        root = Path(os.path.realpath(self.inbox))
        raw = Path(src)
        if raw.is_symlink():
            raise ValueError(OUTSIDE)
        entry = Path(os.path.realpath(raw))
        try:
            rel = entry.relative_to(root)
        except ValueError:
            raise ValueError(OUTSIDE) from None
        if not entry.exists():
            raise FileNotFoundError("The file is no longer in the inbox.")
        if not rel.parts or entry.name == PROJECT_MARKER:
            raise ValueError(OUTSIDE)
        if len(rel.parts) == 2:
            with self._conn() as c:
                known = c.execute("SELECT 1 FROM projects WHERE folder=? AND folder != ''", (rel.parts[0],)).fetchone()
            if not known:
                raise ValueError("Only files dropped straight into a project can be moved.")
        elif len(rel.parts) != 1:
            raise ValueError("Only files dropped straight into a project can be moved.")
        if len(rel.parts) == 1 and self.get(rel.parts[0]) and entry.is_dir():
            raise ValueError("A project folder can't be moved into another project.")
        target = self.folder_path("" if p["builtin"] else p["folder"])
        target.mkdir(parents=True, exist_ok=True)
        if entry.parent == target:
            return entry
        dest = target / entry.name
        stem, suffix = (entry.name, "") if entry.is_dir() else (entry.stem, entry.suffix)
        n = 2
        while dest.exists() or dest.is_symlink():
            dest = target / f"{stem}-{n}{suffix}"
            n += 1
        os.replace(entry, dest)  # one inbox, one filesystem: an atomic rename
        return dest

    def file_names(self, pid: str, limit: int = 20000) -> set[str] | None:
        """Names of the files in a project (None means no limit: the whole inbox)."""
        p = self.get(pid)
        if not p or p["builtin"]:
            return None
        root = self.folder_path(p["folder"])
        names: set[str] = set()
        if root.is_dir():
            for f in root.rglob("*"):
                if f.is_file() and not f.is_symlink():
                    names.add(f.name)
                    if len(names) >= limit:
                        break
        return names

    # ── chats ───────────────────────────────────────────────────────────────
    def chats(self, pid: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM chats WHERE project_id=? AND saved=1 ORDER BY updated_at DESC LIMIT 200",
                             (pid,)).fetchall()
        return [dict(r, saved=bool(r["saved"])) for r in rows]

    def chat(self, cid: str) -> dict | None:
        if not ID.match(cid or ""):
            return None
        with self._conn() as c:
            r = c.execute("SELECT * FROM chats WHERE id=?", (cid,)).fetchone()
            if not r:
                return None
            msgs = c.execute("SELECT role, text, extra, ts FROM messages WHERE chat_id=? ORDER BY id", (cid,)).fetchall()
        d = dict(r, saved=bool(r["saved"]))
        d["messages"] = [{"role": m["role"], "text": m["text"], "ts": m["ts"], **_loads(m["extra"])} for m in msgs]
        return d

    def new_chat(self, pid: str, title: str = "New chat", saved: bool | None = None) -> dict:
        p = self.get(pid)
        if not p:
            raise ValueError("No such project.")
        saved = p["keep_history"] if saved is None else bool(saved)
        cid = secrets.token_hex(6)
        now = time.time()
        with self._conn() as c:
            c.execute("INSERT INTO chats VALUES (?,?,?,?,?,?)", (cid, pid, str(title)[:80] or "New chat", int(saved), now, now))
        return self.chat(cid)

    def update_chat(self, cid: str, title: str | None = None, saved: bool | None = None) -> dict | None:
        ch = self.chat(cid)
        if not ch:
            return None
        with self._conn() as c:
            if title is not None and str(title).strip():
                c.execute("UPDATE chats SET title=? WHERE id=?", (" ".join(str(title).split())[:80], cid))
            if saved is not None:
                c.execute("UPDATE chats SET saved=? WHERE id=?", (int(bool(saved)), cid))
                if not saved:  # going temporary forgets what was kept
                    c.execute("DELETE FROM messages WHERE chat_id=?", (cid,))
        return self.chat(cid)

    def add(self, cid: str, role: str, text: str, extra: dict | None = None) -> None:
        """Keep a message, only when the chat is saved."""
        ch = self.chat(cid)
        if not ch or not ch["saved"]:
            return
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO messages(chat_id, ts, role, text, extra) VALUES (?,?,?,?,?)",
                      (cid, now, role[:12], str(text)[:20000], json.dumps(extra or {}, default=str)[:60000]))
            if role == "user" and ch["title"] == "New chat":
                c.execute("UPDATE chats SET title=? WHERE id=?", (" ".join(str(text).split())[:60], cid))
            c.execute("UPDATE chats SET updated_at=? WHERE id=?", (now, cid))
            c.execute("""DELETE FROM messages WHERE chat_id=? AND id NOT IN
                         (SELECT id FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?)""", (cid, cid, MAX_MESSAGES))

    def history(self, cid: str, n: int = 6) -> list[dict]:
        ch = self.chat(cid)
        if not ch:
            return []
        return [{"role": "user" if m["role"] == "user" else "assistant", "content": m["text"], **({"via": m["via"]} if m.get("via") else {})} for m in ch["messages"][-n:]]

    def delete_chat(self, cid: str) -> bool:
        with self._conn() as c:
            n = c.execute("DELETE FROM chats WHERE id=?", (cid,)).rowcount
            c.execute("DELETE FROM messages WHERE chat_id=?", (cid,))
        return bool(n)

    def clear_history(self, pid: str) -> int:
        with self._conn() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM chats WHERE project_id=?", (pid,)).fetchall()]
            for cid in ids:
                c.execute("DELETE FROM messages WHERE chat_id=?", (cid,))
            c.execute("DELETE FROM chats WHERE project_id=?", (pid,))
        return len(ids)


def _loads(s: str) -> dict:
    try:
        v = json.loads(s or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}
