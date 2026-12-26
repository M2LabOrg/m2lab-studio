"""Back up and restore Studio's own data as one dated zip.

What goes in: jobs and their history (ledger, paused-job checkpoints), projects and chats, lessons,
recipes, receipts, the audit log, the knowledge base and knowledge graph, your settings and policy,
and the results in the outbox (reports, Excel, JSON).

What never goes in: the API key (removed from the saved settings), phone pairings and the owner and
pairing codes (a restored Studio makes new ones), cached model lists, and the inbox. The inbox holds
your original files, which you keep where they already are (iCloud, Drive or this computer).

Restore checks the zip first (its own manifest, checksums, safe paths, size), saves a backup of what
is there now, then puts the files back. The API key and the inbox folder of this computer are kept.
Stdlib only, so the web app can import it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

from .settings import PRODUCT_NAME, Settings

FORMAT = 1
MANIFEST = "manifest.json"
BACKUP_DIR = "backups"  # inside the outbox; never itself backed up
PENDING = "restore-pending.zip"  # inside the state folder: applied when Studio next starts

# State files that must never leave this computer, or that a new install should make afresh
SKIP_STATE = {"owner-code", "pairing-code", "phones.json", "phone-address", "openrouter-models.json", PENDING}
# Settings that belong to this computer, not to the data
LOCAL_SETTINGS = {"api_key", "openrouter_api_key", "inbox"}
MAX_TOTAL_BYTES = 20 * 1024**3  # refuse a zip that would unpack to more than 20 GB
MAX_RATIO = 200  # or that compresses suspiciously well (a zip bomb)


class BackupError(Exception):
    """A backup that can't be read or trusted. The message is safe to show."""


def _is_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _copy_sqlite(src: Path, dst: Path) -> None:
    """A consistent copy of a database that may be open and being written."""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sources(s: Settings, include_outputs: bool) -> list[tuple[str, Path]]:
    """(name in the zip, file on disk) for everything a backup holds."""
    from .policy import policy_path

    out: list[tuple[str, Path]] = []
    state = s.state_dir
    if state.exists():
        for p in sorted(state.rglob("*")):
            rel = p.relative_to(state)
            if not p.is_file() or p.is_symlink() or rel.parts[0] in SKIP_STATE or p.name.startswith("."):
                continue
            if p.suffix in {".db-wal", ".db-shm", ".db-journal", ".tmp"}:
                continue
            out.append((f"state/{rel.as_posix()}", p))
    for name, p in (("kb/indexer.db", s.indexer_db), ("kb/graph.db", s.graph_db)):
        if p.is_file():
            out.append((name, p))
    pol = policy_path()
    if pol.is_file():
        out.append(("policy/m2lab-policy.yaml", pol))
    if include_outputs and s.outbox.exists():
        for p in sorted(s.outbox.rglob("*")):
            rel = p.relative_to(s.outbox)
            if not p.is_file() or p.is_symlink() or rel.parts[0] in {".state", BACKUP_DIR} or p == pol:
                continue
            if any(part.startswith(".") for part in rel.parts):
                continue
            out.append((f"outbox/{rel.as_posix()}", p))
    return out


def create(s: Settings, dest: Path | None = None, include_outputs: bool = True, label: str = "") -> Path:
    """Write a backup zip and return its path (default: ``<outbox>/backups/m2lab-backup-<date>.zip``)."""
    dest = Path(dest) if dest else s.outbox / BACKUP_DIR
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    target = dest / f"m2lab-backup-{stamp}{'-' + label if label else ''}.zip"
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        fd, partial = tempfile.mkstemp(dir=dest, prefix=".backup-", suffix=".zip")
        os.close(fd)
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as zf:
                for i, (name, path) in enumerate(_sources(s, include_outputs)):
                    src = path
                    if name == "state/settings.json":
                        data = json.loads(path.read_text() or "{}")
                        for k in LOCAL_SETTINGS - {"inbox"}:
                            data.pop(k, None)
                        src = tmpdir / f"{i}.json"
                        src.write_text(json.dumps(data, indent=2))
                    elif _is_sqlite(path):
                        src = tmpdir / f"{i}.db"
                        _copy_sqlite(path, src)
                    zf.write(src, name)
                    files.append({"name": name, "size": src.stat().st_size, "sha256": _sha256(src)})
                manifest = {"format": FORMAT, "product": PRODUCT_NAME, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            "outputs": include_outputs, "files": files}
                zf.writestr(MANIFEST, json.dumps(manifest, indent=2))
            os.chmod(partial, 0o600)
            os.replace(partial, target)
        finally:
            if os.path.exists(partial):
                os.unlink(partial)
    return target


def _safe_name(name: str) -> bool:
    """A place :func:`_sources` could have named. Codes, phone pairings and hidden files never come from a backup."""
    p = PurePosixPath(name)
    if not name or p.is_absolute() or ".." in p.parts or "\\" in name or len(p.parts) < 2:
        return False
    top, second = p.parts[0], p.parts[1].lower()  # a Mac or Windows disk ignores upper and lower case
    if top == "state":
        return second not in SKIP_STATE and not p.name.startswith(".")
    if top == "outbox":
        return second != BACKUP_DIR and not any(part.startswith(".") for part in p.parts)
    return top in {"kb", "policy"}


def inspect(zip_path: Path) -> dict:
    """Check a backup without changing anything; returns its manifest. Raises BackupError."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupError("This is not a Studio backup (not a zip file).") from exc
    with zf:
        try:
            manifest = json.loads(zf.read(MANIFEST))
        except (KeyError, json.JSONDecodeError) as exc:
            raise BackupError("This zip has no Studio backup manifest.") from exc
        if manifest.get("format") != FORMAT:
            raise BackupError(f"This backup's format ({manifest.get('format')}) is not one this Studio can read.")
        listed = {f["name"]: f for f in manifest.get("files", []) if isinstance(f, dict) and "name" in f}
        infos = {i.filename: i for i in zf.infolist() if i.filename != MANIFEST}
        if set(listed) != set(infos):
            raise BackupError("The backup's contents don't match its manifest.")
        total = 0
        for name, info in infos.items():
            if not _safe_name(name) or info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise BackupError(f"The backup holds a file at an unsafe place: {name[:80]}")
            total += info.file_size
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1 << 20:
                raise BackupError("The backup looks unsafe to unpack (it expands far too much).")
            if info.file_size != listed[name].get("size"):
                raise BackupError(f"A file in the backup has the wrong size: {name[:80]}")
        if total > MAX_TOTAL_BYTES:
            raise BackupError("The backup is too large to restore here (over 20 GB).")
        manifest["total_bytes"] = total
        return manifest


def restore(s: Settings, zip_path: Path) -> dict:
    """Put a backup back. Saves a backup of the current data first. Stop Studio before calling this
    (the web app stages the zip and applies it at the next start, see :func:`stage`)."""
    from .policy import policy_path
    from .settings import PARKED_KEY, _read_file_settings, switch_provider

    manifest = inspect(zip_path)
    safety = create(s, label="before-restore") if (s.state_dir.exists() or s.indexer_db.exists()) else None
    before = _read_file_settings(s.outbox)
    keep = {k: v for k, v in before.items() if k in LOCAL_SETTINGS}
    targets = {"state": s.state_dir, "outbox": s.outbox}
    with tempfile.TemporaryDirectory(dir=s.outbox if s.outbox.exists() else None) as tmp, zipfile.ZipFile(zip_path) as zf:
        staged = Path(tmp)
        for f in manifest["files"]:
            out = staged / f["name"]
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(f["name"]) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if _sha256(out) != f["sha256"]:
                raise BackupError(f"A file in the backup is damaged: {f['name'][:80]}")
        # Everything checked: now replace. Databases are swapped whole, with their WAL files removed.
        restored = 0
        for f in manifest["files"]:
            top, rest = f["name"].split("/", 1)
            if top == "kb":
                dst = s.indexer_db if rest == "indexer.db" else s.graph_db if rest == "graph.db" else None
            elif top == "policy":
                dst = policy_path()
            else:
                dst = targets[top] / rest
            if dst is None:
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            for side in ("-wal", "-shm", "-journal"):
                Path(str(dst) + side).unlink(missing_ok=True)
            if _same_device(staged, dst.parent):
                os.replace(staged / f["name"], dst)
            else:
                shutil.copyfile(staged / f["name"], dst)
            if top == "state":
                os.chmod(dst, 0o600)
            restored += 1
    if keep:  # this computer's key and inbox folder win over the backup's
        path = s.state_dir / "settings.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        # a backup may name another provider or server: this computer's key must not follow it there
        data.setdefault("provider", "none")
        own = {k: v for k, v in before.items() if k in {"provider", "base_url", "api_key", PARKED_KEY}}
        switch_provider(own, data["provider"], data.get("base_url") or "")
        data.update({k: v for k, v in own.items() if k in {"api_key", PARKED_KEY}})
        if "inbox" in keep:
            data["inbox"] = keep["inbox"]
        path.write_text(json.dumps(data, indent=2))
        os.chmod(path, 0o600)
    return {"restored": restored, "created": manifest.get("created"), "safety_backup": str(safety) if safety else None}


def _same_device(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        return False


# ── restore from the web app: checked now, applied at the next start ─────────
def stage(s: Settings, upload: Path) -> dict:
    """Check an uploaded backup and keep it to be restored when Studio next starts."""
    manifest = inspect(upload)
    s.state_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(upload, s.state_dir / PENDING)
    os.chmod(s.state_dir / PENDING, 0o600)
    return manifest


def pending(s: Settings) -> dict | None:
    p = s.state_dir / PENDING
    if not p.exists():
        return None
    try:
        return inspect(p)
    except BackupError:
        return None


def cancel_pending(s: Settings) -> bool:
    p = s.state_dir / PENDING
    existed = p.exists()
    p.unlink(missing_ok=True)
    return existed


def apply_pending(s: Settings) -> dict | None:
    """Called at start-up before anything opens the databases."""
    p = s.state_dir / PENDING
    if not p.exists():
        return None
    held = s.outbox / BACKUP_DIR / f"restore-{time.strftime('%Y-%m-%d-%H%M%S')}.zip"
    held.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(p), held)  # out of the state folder first, so a failed restore isn't retried forever
    return restore(s, held)
