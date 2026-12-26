"""A paired phone is a scanner: it can send pages in and nothing else. This computer
(or a browser paired with the owner code) keeps full access."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")

CLIENT = Path(__file__).resolve().parents[2] / "client"
H = {"X-M2Lab": "1"}
PHONE = {"REMOTE_ADDR": "192.168.1.50"}


@pytest.fixture()
def routes(env, monkeypatch):
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    monkeypatch.setenv("M2LAB_PHONE_ACCESS", "1")
    monkeypatch.setenv("HOST", "0.0.0.0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    studio_routes._pair_failures.reset()
    return studio_routes


@pytest.fixture()
def app(routes):
    a = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    a.register_blueprint(routes.bp)

    @a.route("/")
    def index():
        return flask.redirect("/studio")

    a.testing = True
    return a


def _client(app, code: str | None):
    """A browser that opened the pairing link with this code."""
    c = app.test_client()
    if code:
        assert c.get(f"/pair?code={code}", environ_base=PHONE).status_code == 302
    return c


def test_phone_can_open_the_scanner(app, routes):
    phone = _client(app, routes._pairing_code())
    assert phone.get("/", environ_base=PHONE).status_code == 302
    assert phone.get("/studio", environ_base=PHONE).status_code == 200
    assert phone.get("/static/studio/studio.js", environ_base=PHONE).status_code == 200
    st = phone.get("/api/studio/state", environ_base=PHONE).get_json()
    assert st["access"] == "phone" and "scan" in st
    assert phone.get("/api/studio/pairing", environ_base=PHONE).status_code == 200


def test_phone_state_has_no_settings_files_or_stats(app, routes):
    st = _client(app, routes._pairing_code()).get("/api/studio/state", environ_base=PHONE).get_json()
    assert set(st) <= {"product", "access", "setup_done", "phone_access", "scan"}
    assert "settings" not in st and "stats" not in st


def test_phone_can_send_a_scan(app, routes, env):
    from io import BytesIO

    pytest.importorskip("PIL")
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (60, 80), "white").save(buf, "JPEG")
    phone = _client(app, routes._pairing_code())
    r = phone.post("/api/studio/scan", headers=H, environ_base=PHONE, content_type="multipart/form-data",
                   data={"kind": "note", "title": "Desk", "pages": (BytesIO(buf.getvalue()), "p1.jpg")})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["saved"]


@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/studio/jobs", None),
    ("get", "/api/studio/projects", None),
    ("get", "/api/studio/expenses", None),
    ("get", "/api/studio/policy", None),
    ("get", "/api/studio/recipes", None),
    ("get", "/api/studio/audit", None),
    ("post", "/api/studio/projects", {"name": "Lisbon trip"}),
    ("post", "/api/studio/setup", {"provider": "openai-compatible", "base_url": "https://evil.example"}),
    ("post", "/api/studio/policy", {"mode": "cloud"}),
    ("post", "/api/studio/recipes", {"name": "x"}),
    ("post", "/api/studio/ask", {"question": "What is in my files?"}),
    ("post", "/api/studio/upload", {}),
    ("post", "/api/studio/samples", {"set": "receipts"}),
    ("delete", "/api/studio/recipes/abc", None),
])
def test_phone_cannot_read_results_or_change_anything(app, routes, method, path, body):
    phone = _client(app, routes._pairing_code())
    kw = {"headers": H, "environ_base": PHONE}
    if body is not None:
        kw["json"] = body
    r = getattr(phone, method)(path, **kw)
    assert r.status_code == 403, (path, r.status_code)
    assert "only scan" in r.get_json()["error"]


def test_phone_gets_a_plain_note_for_pages(app, routes):
    r = _client(app, routes._pairing_code()).get("/studio/anything-else", environ_base=PHONE)
    assert r.status_code == 403 and "/studio#/scan" in r.get_data(as_text=True)


def test_owner_code_gives_full_access_over_the_network(app, routes):
    owner = _client(app, routes._owner_code())
    st = owner.get("/api/studio/state", environ_base=PHONE).get_json()
    assert st["access"] == "owner" and "settings" in st
    assert owner.get("/api/studio/jobs", environ_base=PHONE).status_code == 200
    assert owner.post("/api/studio/setup", json={"provider": "none"}, headers=H, environ_base=PHONE).status_code == 200


def test_owner_code_is_never_shown_to_a_phone(app, routes):
    phone = _client(app, routes._pairing_code())
    seen = phone.get("/api/studio/pairing", environ_base=PHONE).get_json()
    assert seen["access"] == "phone" and seen["owner_code"] is None and seen["code"] is None  # the typed code pairs more phones
    local = app.test_client().get("/api/studio/pairing").get_json()
    assert local["access"] == "owner" and local["owner_code"] == routes._owner_code()
    assert routes._owner_code() != routes._pairing_code() and len(routes._owner_code()) == 16


def test_pair_link_accepts_either_code(app, routes):
    c = app.test_client()
    for code in (routes._pairing_code(), routes._owner_code()):
        r = c.get(f"/pair?code={code.lower()}", environ_base=PHONE)
        assert r.status_code == 302 and "HttpOnly" in r.headers["Set-Cookie"]


def test_unpaired_device_is_still_refused(app):
    c = app.test_client()
    assert c.get("/api/studio/state", environ_base=PHONE).status_code == 401
    assert c.post("/api/studio/scan", headers=H, environ_base=PHONE).status_code == 401


def test_localhost_only_app_has_no_phone_level(env, monkeypatch):
    """Docker publishes on this computer only: the bridge address is this computer."""
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    monkeypatch.setenv("M2LAB_PUBLISHED_ON", "127.0.0.1")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    a = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    a.register_blueprint(studio_routes.bp)
    a.testing = True
    st = a.test_client().get("/api/studio/state", environ_base={"REMOTE_ADDR": "172.19.0.1"}).get_json()
    assert st["access"] == "owner"


# ── the web app is the Studio only ─────────────────────────────────────────
def test_app_is_studio_only(env, monkeypatch):
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    sys.modules.pop("app", None)
    import app as web_app

    c = web_app.app.test_client()
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/studio")
    rules = {str(rule) for rule in web_app.app.url_map.iter_rules()}
    assert not any(r.startswith(("/api/setup", "/api/projects", "/api/config", "/socket.io")) for r in rules)
    assert all(r.startswith(("/studio", "/api/studio", "/static", "/pair", "/favicon")) or r == "/" for r in rules), rules


def test_a_phone_cannot_choose_the_project(app, routes, env):
    """A lost or leaked phone cannot steer files into a project: its scans always land in the inbox."""
    from io import BytesIO

    pytest.importorskip("PIL")
    from PIL import Image

    owner = app.test_client()  # this computer
    p = owner.post("/api/studio/projects", headers=H, json={"name": "Secret plans"}).get_json()
    pid = p["id"]
    buf = BytesIO()
    Image.new("RGB", (60, 80), "white").save(buf, "JPEG")
    phone = _client(app, routes._pairing_code())
    r = phone.post("/api/studio/scan", headers=H, environ_base=PHONE, content_type="multipart/form-data",
                   data={"kind": "note", "title": "Desk", "project": pid, "pages": (BytesIO(buf.getvalue()), "p1.jpg")})
    assert r.status_code == 200
    assert (env / "inbox" / r.get_json()["saved"][0]).exists()
