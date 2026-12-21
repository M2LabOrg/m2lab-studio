"""Twin projects: the review gates, the owner-only switch and the liability safeguards."""

from __future__ import annotations

import ast
import io
import sys
import zipfile
from pathlib import Path

import pytest

from m2lab import twin as tw
from m2lab.settings import load_settings

CLIENT = Path(__file__).resolve().parents[2] / "client"
OK = {"told_client": True, "no_personal_data": True}


@pytest.fixture()
def twin(env, monkeypatch):
    monkeypatch.setenv("M2LAB_OWNER_NAME", "Ada")
    t = tw.Twin(load_settings())
    yield t
    t.close()


def make(t, pipeline="report"):
    return t.create("Food map", "Community group", pipeline, "Map the food banks.\nShow the trend.", OK)


def test_new_project_stops_for_the_owner_with_a_labelled_outline(twin):
    p = make(twin)
    assert p["phase"] == "review" and p["actions"] == ["approve", "edit", "notes", "stop"]
    text = p["files"]["report.md"]
    assert text.startswith(tw.LABEL_START) and "AI-generated draft" in text and "Not yet reviewed by Ada" in text
    assert "> Map the food banks." in text and p["drafter"] == "outline"
    assert not p["packages"]  # nothing made for the client yet


def test_consent_is_required_before_a_project_starts(twin):
    with pytest.raises(tw.DecisionError):
        twin.create("X", "Y", "report", "brief", {"told_client": True})
    with pytest.raises(tw.DecisionError):
        twin.create("X", "Y", "poster", "brief", OK)
    assert twin.projects() == []


def test_full_loop_owner_notes_client_round_and_sign_off(twin):
    pid = make(twin)["id"]
    p = twin.decide(pid, {"action": "notes", "text": "Legend is hard to read"})
    assert p["phase"] == "review" and p["version"] == 2 and "Review notes on version 1 (open items)\n\n- [ ] Legend is hard to read" in p["files"]["report.md"]
    p = twin.decide(pid, {"action": "approve", "confirm": True})
    assert p["phase"] == "client" and p["packages"] == ["for-client-v2.zip"]
    assert p["actions"] == ["feedback", "no_changes", "stop"]
    p = twin.decide(pid, {"action": "feedback", "text": "Add the south of the city"})
    assert p["phase"] == "signoff" and "Client feedback, round 1 (open items)" in p["files"]["report.md"]
    p = twin.decide(pid, {"action": "share_again", "confirm": True})  # one more client round
    assert p["phase"] == "client" and len(p["packages"]) == 2
    p = twin.decide(pid, {"action": "no_changes"})
    assert p["phase"] == "signoff"
    p = twin.decide(pid, {"action": "approve", "confirm": True})
    assert p["phase"] == "delivered" and p["actions"] == [] and p["packages"][-1].startswith("final-")
    kinds = [e["kind"] for e in p["log"]]
    assert kinds[:3] == ["created", "draft", "notes"] and kinds[-2:] == ["signed_off", "delivered"]


def test_approval_needs_an_explicit_confirmation(twin):
    pid = make(twin)["id"]
    for bad in ({"action": "approve"}, {"action": "approve", "confirm": "yes"}, {"action": "share_again", "confirm": True},
                {"action": "feedback", "text": "x"}, {"action": "notes", "text": "  "}, {"action": "send"}, {}):
        with pytest.raises(tw.DecisionError):
            twin.decide(pid, bad)
    p = twin.get(pid)
    assert p["phase"] == "review" and p["version"] == 1 and not p["packages"]


def test_edits_cannot_remove_the_label_or_add_files(twin):
    pid = make(twin)["id"]
    p = twin.decide(pid, {"action": "edit", "files": {"report.md": "# Mine\n\nNo label here."}})
    assert p["files"]["report.md"].startswith(tw.LABEL_START) and "# Mine" in p["files"]["report.md"]
    for files in ({"../evil.md": "x"}, {"new.md": "x"}, {"report.md": 5}):
        with pytest.raises(tw.DecisionError):
            twin.decide(pid, {"action": "edit", "files": files})


def test_packages_carry_the_reviewed_label_privacy_notice_and_ai_note(twin):
    pid = make(twin)["id"]
    p = twin.decide(pid, {"action": "approve", "confirm": True})
    with zipfile.ZipFile(twin.package_path(pid, p["packages"][0])) as z:
        assert sorted(z.namelist()) == ["HOW-THIS-WAS-MADE.md", "PRIVACY-NOTICE.md", "report.md"]
        report = z.read("report.md").decode()
        assert "AI-assisted draft for your review" in report and "reviewed by Ada on" in report
        assert "AI-generated draft." not in report  # the draft label is replaced, not stacked
        assert "not professional advice" in report
        assert "OpenRouter" in z.read("PRIVACY-NOTICE.md").decode()
    with pytest.raises(KeyError):
        twin.package_path(pid, "../../.state/settings.json")


def test_stop_and_delete(twin):
    pid = make(twin, "website")["id"]
    assert "site-plan.md" in twin.get(pid)["files"]
    p = twin.decide(pid, {"action": "stop"})
    assert p["phase"] == "stopped" and p["actions"] == []
    twin.delete(pid)
    assert twin.projects() == [] and not (twin.root / pid).exists()
    with pytest.raises(KeyError):
        twin.get(pid)


def test_survives_a_restart(env, twin):
    pid = make(twin, "repository")["id"]
    twin.decide(pid, {"action": "approve", "confirm": True})
    again = tw.Twin(load_settings())
    try:
        assert again.get(pid)["phase"] == "client"
        assert again.decide(pid, {"action": "no_changes"})["phase"] == "signoff"
    finally:
        again.close()


def test_the_twin_cannot_send_anything_or_call_a_paid_model():
    """No mail, chat, HTTP or model code: packages are made on disk and the owner sends them."""
    src = (Path(tw.__file__)).read_text()
    names = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0] if node.level == 0 else "." + (node.module or ""))
    assert names <= {"__future__", "json", "os", "re", "shutil", "sqlite3", "time", "zipfile", "datetime",
                     "pathlib", "typing", "langgraph", ".settings"}, names


# ── web: owner-only ─────────────────────────────────────────────────────────
@pytest.fixture()
def web(env, monkeypatch):
    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    studio_routes._twin_cache.clear()
    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    yield app.test_client()
    for t in studio_routes._twin_cache.values():
        t.close()
    studio_routes._twin_cache.clear()


H = {"X-M2Lab": "1"}


def test_twin_is_off_unless_the_owner_turns_it_on(web):
    assert web.get("/api/studio/state").get_json()["twin"] is False
    assert web.get("/api/studio/twin").status_code == 404
    assert web.post("/api/studio/twin", headers=H, json={}).status_code == 404


def test_twin_web_flow(web, monkeypatch):
    monkeypatch.setenv("M2LAB_TWIN", "1")
    assert web.get("/api/studio/state").get_json()["twin"] is True
    r = web.post("/api/studio/twin", headers=H, json={"title": "T", "client": "C", "pipeline": "report", "brief": "b"})
    assert r.status_code == 400  # no consent
    p = web.post("/api/studio/twin", headers=H, json={"title": "T", "client": "C", "pipeline": "report", "brief": "b",
                                                      "consent": OK}).get_json()
    assert web.post(f"/api/studio/twin/{p['id']}/decision", json={"action": "stop"}).status_code == 403  # CSRF header
    r = web.post(f"/api/studio/twin/{p['id']}/decision", headers=H, json={"action": "approve", "confirm": True})
    name = r.get_json()["packages"][0]
    dl = web.get(f"/api/studio/twin/{p['id']}/packages/{name}")
    assert dl.status_code == 200 and zipfile.is_zipfile(io.BytesIO(dl.data))
    assert web.get(f"/api/studio/twin/{p['id']}/packages/x.zip").status_code == 404
    assert web.get("/api/studio/twin/nope").status_code == 404
    assert web.delete(f"/api/studio/twin/{p['id']}", headers=H, json={}).status_code == 400
    assert web.delete(f"/api/studio/twin/{p['id']}", headers=H, json={"confirm": True}).status_code == 200


def test_twin_is_hidden_from_phones_and_other_devices(web, monkeypatch):
    monkeypatch.setenv("M2LAB_TWIN", "1")
    monkeypatch.setenv("M2LAB_PHONE_ACCESS", "1")
    import studio_routes

    phone = {"REMOTE_ADDR": "192.168.1.20"}
    web.set_cookie("m2lab_pair", studio_routes._pairing_code())
    assert web.get("/api/studio/twin", environ_base=phone).status_code == 403
    st = web.get("/api/studio/state", environ_base=phone).get_json()
    assert "twin" not in st
    web.delete_cookie("m2lab_pair")
    assert web.get("/api/studio/twin", environ_base=phone).status_code == 401
