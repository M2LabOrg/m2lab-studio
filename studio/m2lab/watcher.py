"""The watched folder.

Drop a file in the inbox and it is processed. Drop a *folder* and everything in
it is processed together as one "package" (a drawing with its BOM and spec,
for example), so the agent can cross-check them.

Safety
* Dropped files are untrusted. Symlinks are ignored, every path is resolved
  and must stay inside the inbox (no traversal), hidden and temporary files
  are ignored, there are size, count and type limits, and archives are never
  unpacked.
* Files are read in place and never modified or executed.
* A file is processed once it has stopped changing (copying finished).
"""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from .ledger import Ledger
from .settings import ALLOWED_EXTENSIONS, Settings, scrub

log = logging.getLogger("m2lab.inbox")

SETTLE_SECONDS = 2.0
IN_FLIGHT = ("queued", "extracting", "checking", "planning", "thinking", "forecasting", "publishing")
INTERRUPTED = "Stopped when Studio restarted. It is being run again."
INTERRUPTED_GONE = "Stopped when Studio restarted. The file is no longer in the inbox."
INTERRUPTED_STOPPING = "Stopped by you (Studio restarted before it finished stopping)."
IGNORED = re.compile(r"(^\.|^~\$|\.(part|crdownload|tmp|download|swp)$|^Thumbs\.db$|^desktop\.ini$)", re.IGNORECASE)


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:40].lower() or "file"


class InboxError(ValueError):
    pass


PROJECT_MARKER = ".m2lab-project"


def is_project_folder(path: Path) -> bool:
    """A project folder (it has a marker file): each file or folder inside it is a separate drop."""
    try:
        return path.is_dir() and not path.is_symlink() and (path / PROJECT_MARKER).is_file()
    except OSError:
        return False


def safe_entries(settings: Settings, entry: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Files to process for an inbox entry, plus reasons for anything skipped.

    Returns ``([(abs_path, rel_path), ...], [skip reasons])``.
    """
    inbox = settings.inbox.resolve()
    skipped: list[str] = []
    out: list[tuple[str, str]] = []

    def check(p: Path) -> bool:
        rel = p.relative_to(settings.inbox) if p.is_relative_to(settings.inbox) else p.name
        if p.is_symlink():
            skipped.append(f"{rel}: symbolic links are not followed")
            return False
        real = p.resolve()
        if not real.is_relative_to(inbox):
            skipped.append(f"{rel}: outside the inbox")
            return False
        if IGNORED.search(p.name):
            return False
        if not p.is_file():
            return False
        if p.suffix.lower() not in ALLOWED_EXTENSIONS:
            skipped.append(f"{rel}: file type {p.suffix or '(none)'} is not supported yet")
            return False
        size = p.stat().st_size
        if size == 0:
            skipped.append(f"{rel}: empty file")
            return False
        if size > settings.max_file_mb * 1024 * 1024:
            skipped.append(f"{rel}: larger than {settings.max_file_mb} MB")
            return False
        return True

    if entry.is_symlink():
        return [], [f"{entry.name}: symbolic links are not followed"]
    if entry.is_dir():
        for root, dirs, files in os.walk(entry, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not Path(root, d).is_symlink())
            for fn in sorted(files):
                p = Path(root) / fn
                if check(p):
                    out.append((str(p.resolve()), str(p.relative_to(settings.inbox))))
                if len(out) >= settings.max_files_per_job:
                    skipped.append(f"Only the first {settings.max_files_per_job} files of {entry.name} were taken")
                    return out, skipped
    elif check(entry):
        out.append((str(entry.resolve()), entry.name))
    return out, skipped


def fingerprint(sources: list[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for abs_path, rel in sorted(sources, key=lambda x: x[1]):
        h.update(rel.encode())
        with open(abs_path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    return h.hexdigest()


def _snapshot(entry: Path) -> tuple:
    try:
        if entry.is_dir():
            items = []
            for root, _, files in os.walk(entry, followlinks=False):
                for fn in files:
                    st = (Path(root) / fn).lstat()
                    items.append((fn, st.st_size, int(st.st_mtime)))
            return tuple(sorted(items))
        st = entry.lstat()
        return (st.st_size, int(st.st_mtime))
    except FileNotFoundError:
        return ()


class Inbox:
    """Watches the inbox, queues settled entries, runs one job at a time."""

    def __init__(self, settings: Settings, pipeline_factory, ledger: Ledger | None = None, reprocess: bool = False):
        self.s = settings
        self.ledger = ledger or Ledger(settings.ledger_db)
        self.pipeline_factory = pipeline_factory
        self.reprocess = reprocess
        self.pending: dict[Path, tuple[float, tuple]] = {}
        self.lock = threading.Lock()
        self.jobs: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self._pipeline = None
        settings.inbox.mkdir(parents=True, exist_ok=True)
        settings.outbox.mkdir(parents=True, exist_ok=True)

    @property
    def pipeline(self):
        if self._pipeline is None:
            self._pipeline = self.pipeline_factory()
        return self._pipeline

    def reload_settings(self) -> None:
        """The saved setup changed: the next job builds its pipeline again, with the new settings."""
        self._pipeline = None

    # ── change detection ────────────────────────────────────────────────────
    def top_entry(self, path: Path) -> Path | None:
        try:
            rel = Path(path).absolute().relative_to(self.s.inbox.absolute())
        except ValueError:
            return None
        if not rel.parts:
            return None
        top = self.s.inbox / rel.parts[0]
        if is_project_folder(top):  # a project folder holds many drops: each child is its own job
            return top / rel.parts[1] if len(rel.parts) > 1 else None
        return top

    def touch(self, path: Path) -> None:
        entry = self.top_entry(path)
        if entry is None or IGNORED.search(entry.name):
            return
        with self.lock:
            self.pending[entry] = (time.time(), _snapshot(entry))

    def scan_existing(self) -> None:
        for entry in sorted(self.s.inbox.iterdir()):
            if IGNORED.search(entry.name):
                continue
            if is_project_folder(entry):
                for child in sorted(entry.iterdir()):
                    if not IGNORED.search(child.name):
                        self.touch(child)
            else:
                self.touch(entry)

    def settle(self) -> None:
        now = time.time()
        ready = []
        with self.lock:
            for entry, (t, snap) in list(self.pending.items()):
                if now - t < SETTLE_SECONDS:
                    continue
                cur = _snapshot(entry)
                if cur != snap:  # still being copied
                    self.pending[entry] = (now, cur)
                    continue
                ready.append(entry)
                del self.pending[entry]
        for entry in ready:
            # A folder that became a project after it was first seen holds separate drops: its
            # children are queued on their own, so don't run the whole folder as one job.
            if entry.exists() and not is_project_folder(entry):
                try:
                    self.submit(entry)
                except Exception as exc:  # unreadable or vanished file: never let it kill the watcher
                    log.error("Could not queue %s: %s", entry.name, scrub(str(exc)))

    def submit(self, entry: Path, recipe: dict | None = None, reprocess: bool | None = None) -> str | None:
        """Queue an inbox entry. ``reprocess`` overrides the inbox-wide setting for this one call."""
        reprocess = self.reprocess if reprocess is None else reprocess
        sources, skipped = safe_entries(self.s, entry)
        if not sources:
            if skipped:
                job_id = self._job_id(entry.name, "skip")
                self.ledger.create_job(job_id, str(entry), entry.name, fingerprint="", mode="")
                self.ledger.update(job_id, summary="; ".join(skipped)[:500])
                self.ledger.set_status(job_id, "skipped", "; ".join(skipped)[:300])
            return None
        fp = fingerprint(sources)
        if not reprocess:
            prev = self.ledger.seen_fingerprint(fp)
            if prev:
                log.info("Already processed %s as %s", entry.name, prev)
                return prev
        job_id = self._job_id(entry.name, fp)
        self.ledger.create_job(job_id, str(entry), entry.name, fp)
        for reason in skipped:
            self.ledger.event(job_id, "warning", reason, {})
        rel_root = str(entry.relative_to(self.s.inbox))
        self.jobs.put(("run", job_id, entry.name, sources, rel_root, recipe))
        return job_id

    def _job_id(self, name: str, fp: str) -> str:
        # Two drops of the same file (or two skipped files with the same name) in one second
        # must not share an id: create_job would overwrite the first job's row.
        base = f"{datetime.now():%Y%m%d-%H%M%S}-{_slug(Path(name).stem)}-{fp[:6]}"
        job_id, n = base, 1
        while self.ledger.get_job(job_id) is not None:
            n += 1
            job_id = f"{base}-{n}"
        return job_id

    def recover_interrupted(self) -> list[str]:
        """Jobs that were mid-way when the app stopped would otherwise stay "in progress" forever.

        Mark them failed (with a plain reason) so the next scan of the inbox runs their files
        again: the fingerprint check ignores failed jobs. Paused reviews are not touched; they
        resume from their checkpoint.
        """
        stuck = []
        for status in IN_FLIGHT:
            for job in self.ledger.jobs_with_status(status):
                again = Path(job["source"]).exists()
                self.ledger.set_status(job["id"], "failed", INTERRUPTED if again else INTERRUPTED_GONE)
                stuck.append(job["id"])
        for job in self.ledger.jobs_with_status("stopping"):  # the person asked to stop it: don't run it again
            self.ledger.set_status(job["id"], "cancelled", INTERRUPTED_STOPPING)
        if stuck:
            log.info("Running again %d job(s) interrupted by a restart", len(stuck))
        return stuck

    # ── worker ──────────────────────────────────────────────────────────────
    def poll_decisions(self) -> None:
        for job_id, decision in self.ledger.pending_decisions():
            self.ledger.consume_decision(job_id)
            self.jobs.put(("resume", job_id, decision))

    def work_once(self, timeout: float = 0.5) -> bool:
        try:
            item = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return False
        try:
            if item[0] == "run":
                _, job_id, name, sources, rel_root, recipe = item
                if (self.ledger.get_job(job_id) or {}).get("status") in {"cancelled", "stopping"}:
                    self.ledger.set_status(job_id, "cancelled")
                    return True
                log.info("Processing %s (%d file(s))", name, len(sources))
                res = self.pipeline.run(job_id, name, sources, rel_root, recipe=recipe)
            else:
                _, job_id, decision = item
                log.info("Resuming %s after review: %s", job_id, decision.get("action"))
                res = self.pipeline.resume(job_id, decision)
            log.info("%s → %s", job_id, res.get("status"))
        except Exception as exc:  # never let one file kill the inbox
            log.error("Job failed: %s", scrub(str(exc)))
            if item[0] == "run":  # failed before the pipeline could record it: don't leave it "queued"
                try:
                    if (self.ledger.get_job(item[1]) or {}).get("status") == "queued":
                        self.ledger.set_status(item[1], "failed", scrub(f"{type(exc).__name__}: {exc}")[:300])
                except Exception:
                    pass
        return True

    def run_forever(self) -> None:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        inbox = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if event.event_type in {"created", "modified", "moved"}:
                    inbox.touch(Path(getattr(event, "dest_path", "") or event.src_path))

        observer = Observer()
        observer.schedule(Handler(), str(self.s.inbox), recursive=True)
        observer.start()
        self.recover_interrupted()
        self.scan_existing()
        log.info("Watching %s → results in %s", self.s.inbox, self.s.outbox)
        try:
            while not self.stop.is_set():
                try:
                    self.settle()
                    self.poll_decisions()
                except Exception as exc:  # e.g. the ledger is briefly locked: try again on the next tick
                    log.error("Inbox check failed: %s", scrub(str(exc)))
                self.work_once(timeout=0.5)
        finally:
            observer.stop()
            observer.join(timeout=5)

    def drain(self) -> None:
        """Process everything queued now (used by `m2lab run` and tests)."""
        self.scan_existing()
        time.sleep(0)  # entries are settled immediately below
        with self.lock:
            entries = list(self.pending)
            self.pending.clear()
        for e in entries:
            self.submit(e)
        while self.work_once(timeout=0.1):
            pass
