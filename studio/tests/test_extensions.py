"""Extensions: packages named in M2LAB_EXTENSIONS add owner-only pages; phones and strangers get nothing."""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")
CLIENT = Path(__file__).resolve().parents[2] / "client"
H = {"X-M2Lab": "1"}


@pytest.fixture()
def ext_web(env, tmp_path, monkeypatch):
    pkg = tmp_path / "extpkg" / "demo_ext"
    (pkg / "static").mkdir(parents=True)
    (pkg / "static" / "demo.js").write_text("(window.M2LabExt = window.M2LabExt || []).push(() => {});")
    (pkg / "__init__.py").write_text(textwrap.dedent('''
        from flask import Blueprint, jsonify
        bp = Blueprint("demo_ext_api", __name__)

        def register(studio):
            @bp.route("/api/studio/demo", methods=["GET", "POST"])
            def demo():
                studio.owner_only()
                return jsonify({"ok": True})
            studio.blueprint(bp)
            studio.page("demo", "Demo", "demo.js")
    '''))
    monkeypatch.syspath_prepend(str(tmp_path / "extpkg"))
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import extensions
    import studio_routes

    monkeypatch.setattr(extensions, "PAGES", [])
    monkeypatch.setattr(extensions, "LOADED", [])
    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app, extensions, studio_routes


def test_nothing_loads_unless_named(ext_web):
    app, extensions, studio_routes = ext_web
    assert extensions.load(app, studio_routes._owner_only, studio_routes.S) == []
    c = app.test_client()
    assert c.get("/api/studio/state").get_json()["extensions"] == []
    assert c.get("/api/studio/demo").status_code == 404


def test_named_extension_adds_an_owner_page(ext_web, monkeypatch):
    app, extensions, studio_routes = ext_web
    monkeypatch.setenv("M2LAB_EXTENSIONS", "demo_ext, ../evil, Not-Valid")
    assert extensions.load(app, studio_routes._owner_only, studio_routes.S) == ["demo_ext"]
    c = app.test_client()
    assert c.get("/api/studio/state").get_json()["extensions"] == [{"route": "demo", "label": "Demo"}]
    page = c.get("/studio").get_data(as_text=True)
    assert '<script src="/ext/demo_ext/demo.js' in page
    assert c.get("/ext/demo_ext/demo.js").status_code == 200
    assert c.get("/api/studio/demo").get_json() == {"ok": True}
    assert c.post("/api/studio/demo").status_code == 403  # Studio's write guard still applies


def test_phones_never_see_extensions(ext_web, monkeypatch):
    app, extensions, studio_routes = ext_web
    monkeypatch.setenv("M2LAB_EXTENSIONS", "demo_ext")
    monkeypatch.setenv("M2LAB_PHONE_ACCESS", "1")
    extensions.load(app, studio_routes._owner_only, studio_routes.S)
    c = app.test_client()
    phone = {"REMOTE_ADDR": "192.168.1.20"}
    c.get(f"/pair?code={studio_routes._pairing_code()}", environ_base=phone)
    assert c.get("/api/studio/demo", environ_base=phone).status_code == 403
    assert c.get("/ext/demo_ext/demo.js", environ_base=phone).status_code == 403
    assert "demo.js" not in c.get("/studio", environ_base=phone).get_data(as_text=True)


def test_pages_cannot_take_studio_routes_or_outside_files(ext_web, tmp_path):
    app, extensions, _ = ext_web
    s = extensions.Studio(app, "x", tmp_path, lambda: None, None)
    for route, script in (("inbox", "a.js"), ("Bad", "a.js"), ("ok", "../a.js"), ("ok", "missing.js")):
        with pytest.raises(ValueError):
            s.page(route, "L", script)
