"""Projects: folders with their own chats, saved or temporary history, scoped questions."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")

CLIENT = Path(__file__).resolve().parents[2] / "client"
H = {"X-M2Lab": "1"}


@pytest.fixture()
def web(env, monkeypatch):
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def test_project_store(env):
    from m2lab.projects import Projects
    from m2lab.watcher import is_project_folder

    pr = Projects(env / "outbox" / ".state" / "projects.db", env / "inbox")
    assert [p["id"] for p in pr.list()] == ["all"]
    p = pr.create("Pump redesign!")
    assert p["id"] == p["folder"] == "pump-redesign" and is_project_folder(env / "inbox" / "pump-redesign")
    assert pr.create("Pump redesign")["folder"] == "pump-redesign-2"
    with pytest.raises(ValueError):
        pr.create("   ")
    assert pr.project_for_path(env / "inbox" / "pump-redesign" / "a.pdf") == "pump-redesign"
    assert pr.project_for_path(env / "inbox" / "a.pdf") == "all"
    assert pr.project_for_path("/etc/passwd") == "all"

    saved = pr.new_chat(p["id"])
    pr.add(saved["id"], "user", "What is the shaft material?")
    pr.add(saved["id"], "bot", "42CrMo4 [1]", {"sources": [{"ref": "1"}]})
    ch = pr.chat(saved["id"])
    assert ch["title"] == "What is the shaft material?" and ch["messages"][1]["sources"] == [{"ref": "1"}]
    assert pr.history(saved["id"])[0] == {"role": "user", "content": "What is the shaft material?"}

    temp = pr.new_chat(p["id"], saved=False)
    pr.add(temp["id"], "user", "secret question")
    assert pr.chat(temp["id"])["messages"] == [] and temp["id"] not in [c["id"] for c in pr.chats(p["id"])]

    pr.update_chat(saved["id"], saved=False)  # making a chat temporary forgets it
    assert pr.chat(saved["id"])["messages"] == []

    pr.update(p["id"], keep_history=False)
    assert pr.new_chat(p["id"])["saved"] is False
    assert pr.delete("all") is False
    assert pr.delete(p["id"]) and (env / "inbox" / "pump-redesign").is_dir()  # files are left alone
    with pytest.raises(ValueError):
        pr.folder_path("../outside")


def test_project_folder_drops_are_separate_jobs(env, samples):
    from m2lab.ledger import Ledger
    from m2lab.projects import Projects
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    pr = Projects(s.state_dir / "projects.db", s.inbox)
    folder = s.inbox / pr.create("Bracket work")["folder"]
    shutil.copy(samples / "AC-1042_mounting-bracket.pdf", folder)
    (folder / "notes.txt").write_text("Bracket notes: galvanise after machining.")
    inbox = Inbox(s, lambda: None, ledger=Ledger(s.ledger_db))
    assert inbox.top_entry(folder / "notes.txt") == folder / "notes.txt"
    assert inbox.top_entry(folder) is None
    assert inbox.top_entry(s.inbox / "plain" / "x.txt") == s.inbox / "plain"
    inbox.scan_existing()
    assert set(inbox.pending) == {folder / "AC-1042_mounting-bracket.pdf", folder / "notes.txt"}


def test_a_file_already_in_the_inbox_is_processed_again_in_a_new_project(env):
    """It used to be skipped as "already processed", so the new project stayed empty with no message."""
    from m2lab.ledger import Ledger
    from m2lab.projects import Projects
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    (s.inbox / "paper.txt").write_text("Cold case: guillemots in the Barents Sea")
    inbox = Inbox(s, lambda: None, ledger=Ledger(s.ledger_db))
    first = inbox.submit(s.inbox / "paper.txt")
    inbox.ledger.set_status(first, "done")
    assert inbox.submit(s.inbox / "paper.txt") == first  # same place again: still a duplicate

    folder = s.inbox / Projects(s.state_dir / "projects.db", s.inbox).create("Significance")["folder"]
    shutil.copy(s.inbox / "paper.txt", folder / "paper.txt")
    in_project = inbox.submit(folder / "paper.txt")
    assert in_project and in_project != first
    assert inbox.ledger.get_job(in_project)["source"] == str(folder / "paper.txt")


def test_projects_api_and_saved_chats(web, env):
    r = web.post("/api/studio/projects", headers=H, json={"name": "Lisbon trip", "keep_history": True})
    pid = r.get_json()["id"]
    assert web.post("/api/studio/projects", json={"name": "x"}).status_code == 403  # CSRF header
    assert [p["id"] for p in web.get("/api/studio/projects").get_json()] == ["all", pid]

    chat = web.post(f"/api/studio/projects/{pid}/chats", headers=H, json={}).get_json()
    assert chat["saved"] is True
    ans = web.post("/api/studio/ask", headers=H, json={"question": "hotel total?", "project": pid, "chat_id": chat["id"]})
    assert ans.status_code == 200
    kept = web.get(f"/api/studio/chats/{chat['id']}").get_json()
    assert [m["role"] for m in kept["messages"]] == ["user", "bot"] and kept["title"] == "hotel total?"
    assert [c["id"] for c in web.get(f"/api/studio/projects/{pid}/chats").get_json()] == [chat["id"]]

    temp = web.post(f"/api/studio/projects/{pid}/chats", headers=H, json={"saved": False}).get_json()
    web.post("/api/studio/ask", headers=H, json={"question": "private?", "project": pid, "chat_id": temp["id"]})
    assert web.get(f"/api/studio/chats/{temp['id']}").get_json()["messages"] == []

    # a chat cannot be used from another project
    web.post("/api/studio/ask", headers=H, json={"question": "leak?", "project": "all", "chat_id": chat["id"]})
    assert len(web.get(f"/api/studio/chats/{chat['id']}").get_json()["messages"]) == 2

    assert web.delete(f"/api/studio/projects/{pid}/chats", headers=H).get_json()["deleted"] == 2
    assert web.get(f"/api/studio/chats/{chat['id']}").status_code == 404
    assert web.post("/api/studio/projects/all", headers=H, json={"name": "Renamed"}).get_json()["name"] == "All files"
    assert web.delete("/api/studio/projects/all", headers=H).get_json()["ok"] is False
    assert web.get("/api/studio/projects/../chats").status_code == 404


def test_upload_and_samples_go_to_the_project(web, env):
    import io

    pid = web.post("/api/studio/projects", headers=H, json={"name": "Shop drawings"}).get_json()["id"]
    r = web.post("/api/studio/upload", headers=H, content_type="multipart/form-data",
                 data={"project": pid, "files": [(io.BytesIO(b"hello"), "a.txt")]}).get_json()
    assert r["saved"] == [f"{pid}/a.txt"]
    r = web.post("/api/studio/upload", headers=H, content_type="multipart/form-data",
                 data={"project": "../../etc", "files": [(io.BytesIO(b"hello"), "b.txt")]}).get_json()
    assert r["saved"] == ["b.txt"]  # unknown project: plain inbox
    jobs = web.get(f"/api/studio/jobs?project={pid}").get_json()
    assert jobs == []


def test_folder_rules_keep_sources_from_the_model(env, monkeypatch):
    from m2lab import ask
    from m2lab import policy as pol
    from m2lab.settings import load_settings

    s = load_settings()
    (s.inbox / "private").mkdir()
    (s.inbox / "private" / "salary.txt").write_text("x")
    (s.inbox / "open.txt").write_text("y")
    policy = {"folders": [{"match": "private/**", "block_llm": True}]}
    monkeypatch.setattr(s, "provider", "openrouter", raising=False)
    monkeypatch.setattr(s, "model", "some/model", raising=False)
    assert ask._blocked_names(policy, s) == {"salary.txt"}
    assert ask._file_allowed(policy, s, str(s.inbox / "open.txt"))
    assert not ask._file_allowed(policy, s, str(s.inbox / "private" / "salary.txt"))
    assert pol.decide(policy, "openrouter", "m", "private/chat").allowed is False  # a project's chats follow its folder rules


def test_move_a_file_into_and_out_of_a_project(web, env):
    """Moving keeps the file (never deletes it), keeps its job, and the watcher does not run it again."""
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox, fingerprint, safe_entries

    s = load_settings()
    led = Ledger(s.ledger_db)
    pid = web.post("/api/studio/projects", headers=H, json={"name": "Barents paper"}).get_json()["id"]
    other = web.post("/api/studio/projects", headers=H, json={"name": "Other"}).get_json()["id"]
    f = s.inbox / "paper.txt"
    f.write_text("Cold case: the guillemots of the Barents Sea.")
    fp = fingerprint(safe_entries(s, f)[0])
    led.create_job("20261212-150000-paper-abc123", str(f), "paper.txt", fp)
    led.set_status("20261212-150000-paper-abc123", "queued")
    jid = "20261212-150000-paper-abc123"

    busy = web.post(f"/api/studio/jobs/{jid}/move", headers=H, json={"project": pid})
    assert busy.status_code == 409  # still being worked on
    led.set_status(jid, "done")
    assert web.post(f"/api/studio/jobs/{jid}/move", json={"project": pid}).status_code == 403  # CSRF header

    r = web.post(f"/api/studio/jobs/{jid}/move", headers=H, json={"project": pid}).get_json()
    assert r["project"] == pid and not f.exists() and (s.inbox / pid / "paper.txt").is_file()
    assert [j["id"] for j in web.get(f"/api/studio/jobs?project={pid}").get_json()] == [jid]
    inbox = Inbox(s, lambda: None, ledger=led)
    assert inbox.submit(s.inbox / pid / "paper.txt") == jid  # already processed: no second run

    # a name already taken in the target gets a number, nothing is overwritten
    (s.inbox / other / "paper.txt").write_text("someone else's paper")
    r = web.post(f"/api/studio/jobs/{jid}/move", headers=H, json={"project": other}).get_json()
    assert r["name"] == "paper-2.txt" and (s.inbox / other / "paper.txt").read_text() == "someone else's paper"

    # out of every project, back to the inbox
    r = web.post(f"/api/studio/jobs/{jid}/move", headers=H, json={"project": "all"}).get_json()
    assert r["project"] == "all" and (s.inbox / "paper-2.txt").is_file()
    assert web.post(f"/api/studio/jobs/{jid}/move", headers=H, json={"project": "nope"}).status_code == 404
    assert web.post("/api/studio/jobs/../../etc/move", headers=H, json={"project": pid}).status_code == 404


def test_move_refuses_paths_outside_the_inbox(env, tmp_path):
    from m2lab.projects import Projects

    pr = Projects(env / "outbox" / ".state" / "projects.db", env / "inbox")
    p = pr.create("Pump")
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    with pytest.raises(ValueError):
        pr.move_entry(outside, p["id"])
    link = env / "inbox" / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        pr.move_entry(link, p["id"])
    deep = env / "inbox" / "pkg" / "inner.txt"
    deep.parent.mkdir()
    deep.write_text("x")
    with pytest.raises(ValueError):
        pr.move_entry(deep, p["id"])  # part of a dropped folder, not a drop of its own
    with pytest.raises(ValueError):
        pr.move_entry(env / "inbox" / p["folder"], "all")
    assert outside.read_text() == "x"
