"""Back up and restore: everything comes back, the API key and phone pairings never leave."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

from m2lab import backup, lessons
from m2lab.ledger import Ledger
from m2lab.settings import load_settings, save_setup

KEY = "sk-or-v1-abcdefghijklmnop1234"


def _populate(env: Path):
    s = load_settings()
    save_setup(s.outbox, {"provider": "openrouter", "api_key": KEY, "model": "deepseek/deepseek-v4-pro", "hitl": "always"})
    Ledger(s.ledger_db).create_job("job-1", str(s.inbox / "a.pdf"), "a.pdf", "fp-1")
    lessons._save(s.state_dir, [{"id": "abcdef123456", "text": "Don't flag the title block font."}])
    (s.state_dir / "owner-code").write_text("SECRETOWNER")
    (s.state_dir / "phones.json").write_text("{}")
    s.graph_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(s.graph_db) as c:
        c.execute("create table n(x)")
        c.execute("insert into n values ('pump')")
    (s.outbox / "job-1").mkdir(parents=True, exist_ok=True)
    (s.outbox / "job-1" / "report.md").write_text("# Report")
    return s


def test_backup_holds_the_data_but_never_the_key_or_pairings(env):
    s = _populate(env)
    path = backup.create(s)
    assert path.parent == s.outbox / "backups" and path.name.startswith("m2lab-backup-")
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        assert {"state/ledger.db", "state/lessons.json", "state/settings.json", "kb/graph.db", "outbox/job-1/report.md"} <= names
        assert not any("owner-code" in n or "phones.json" in n for n in names)
        settings = json.loads(zf.read("state/settings.json"))
        assert "api_key" not in settings and settings["model"] == "deepseek/deepseek-v4-pro"
        assert KEY.encode() not in b"".join(zf.read(n) for n in names)
    assert backup.inspect(path)["files"]
    # a second backup never contains the first one
    with zipfile.ZipFile(backup.create(s, include_outputs=False)) as zf:
        assert not any(n.startswith("outbox/") for n in zf.namelist())


def test_restore_brings_everything_back_and_keeps_this_computers_key(env):
    s = _populate(env)
    path = backup.create(s)
    # things change after the backup
    lessons._save(s.state_dir, [])
    save_setup(s.outbox, {"hitl": "off"})
    (s.outbox / "job-1" / "report.md").write_text("changed")
    with sqlite3.connect(s.graph_db) as c:
        c.execute("delete from n")
    done = backup.restore(s, path)
    assert done["restored"] >= 5 and Path(done["safety_backup"]).exists()
    s2 = load_settings()
    saved = json.loads(s2.settings_file.read_text())
    assert saved["api_key"] == KEY and s2.hitl == "always"
    assert lessons.load(s2.state_dir)[0]["id"] == "abcdef123456"
    assert (s.outbox / "job-1" / "report.md").read_text() == "# Report"
    with sqlite3.connect(s.graph_db) as c:
        assert c.execute("select x from n").fetchall() == [("pump",)]
    assert Ledger(s.ledger_db).get_job("job-1")


def _zip(tmp_path: Path, files: dict, manifest: dict | None = None) -> Path:
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if manifest is not None:
            zf.writestr(backup.MANIFEST, json.dumps(manifest))
    return p


@pytest.mark.parametrize("name", ["../evil.txt", "/etc/passwd", "state/../../evil", "other/x", "state"])
def test_restore_refuses_unsafe_paths(tmp_path, name):
    m = {"format": 1, "files": [{"name": name, "size": 1, "sha256": "0"}]}
    with pytest.raises(backup.BackupError):
        backup.inspect(_zip(tmp_path, {name: "x"}, m))


def test_restore_refuses_damage_and_strangers(env, tmp_path):
    s = load_settings()
    with pytest.raises(backup.BackupError, match="not a zip"):
        (tmp_path / "n.zip").write_text("hello")
        backup.inspect(tmp_path / "n.zip")
    with pytest.raises(backup.BackupError, match="manifest"):
        backup.inspect(_zip(tmp_path, {"state/a.json": "{}"}))
    with pytest.raises(backup.BackupError, match="match"):
        backup.inspect(_zip(tmp_path, {"state/a.json": "{}", "state/b.json": "{}"},
                            {"format": 1, "files": [{"name": "state/a.json", "size": 2, "sha256": "0"}]}))
    with pytest.raises(backup.BackupError, match="damaged"):
        backup.restore(s, _zip(tmp_path, {"state/a.json": "{}"},
                               {"format": 1, "files": [{"name": "state/a.json", "size": 2, "sha256": "0" * 64}]}))
    assert not (s.state_dir / "a.json").exists()


def test_pending_restore_is_applied_once_at_start(env):
    s = _populate(env)
    path = backup.create(s)
    lessons._save(s.state_dir, [])
    assert backup.stage(s, path)["files"]
    assert backup.pending(s)
    done = backup.apply_pending(s)
    assert done["restored"] and lessons.load(s.state_dir)
    assert backup.pending(s) is None and backup.apply_pending(s) is None


# ── web: Settings → Backup ─────────────────────────────────────────────────
H = {"X-M2Lab": "1"}
CLIENT = Path(__file__).resolve().parents[2] / "client"


@pytest.fixture()
def web(env, monkeypatch):
    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def test_settings_backup_download_and_staged_restore(web, env):
    _populate(env)
    assert web.post("/api/studio/backups", headers={}, json={}).status_code == 403  # CSRF header required
    made = web.post("/api/studio/backups", headers=H, json={"outputs": False}).get_json()
    listed = web.get("/api/studio/backups").get_json()
    assert listed["backups"][0]["name"] == made["name"] and listed["pending"] is None
    got = web.get(f"/api/studio/backups/{made['name']}")
    assert got.status_code == 200 and got.data[:2] == b"PK"
    assert web.get("/api/studio/backups/..%2Fsettings.json").status_code == 404
    bad = web.post("/api/studio/restore", headers=H, data={"file": (io.BytesIO(b"nope"), "x.zip")})
    assert bad.status_code == 400 and "not a zip" in bad.get_json()["error"]
    ok = web.post("/api/studio/restore", headers=H, data={"file": (io.BytesIO(got.data), made["name"])})
    assert ok.status_code == 200 and web.get("/api/studio/backups").get_json()["pending"]
    assert web.delete("/api/studio/restore", headers=H).get_json()["cancelled"] is True


def test_phones_cannot_make_or_download_backups(web, env, monkeypatch):
    import studio_routes

    monkeypatch.setattr(studio_routes, "access_level", lambda: "phone")
    assert web.post("/api/studio/backups", headers=H, json={}).status_code == 403


def test_cli_backup_and_restore(env, capsys):
    from m2lab.cli import main

    _populate(env)
    assert main(["backup", "--no-outputs"]) == 0
    out = capsys.readouterr().out
    zp = out.split("Backup saved: ")[1].split(" (")[0]
    assert main(["restore", zp, "--yes"]) == 0
    assert "kept" in capsys.readouterr().out
    assert main(["restore", str(env / "missing.zip"), "--yes"]) == 1
