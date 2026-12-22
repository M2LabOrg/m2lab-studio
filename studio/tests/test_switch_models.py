"""Switching between OpenRouter and local models: nothing is lost, and no key goes to another server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from m2lab import backup
from m2lab.eyes import eyes_settings
from m2lab.local_models import list_local
from m2lab.settings import load_settings, save_setup

from .test_studio_web import H, web  # noqa: F401

KEY = "sk-or-v1-" + "k" * 40
CLOUD = {"provider": "openrouter", "api_key": KEY, "model": "deepseek/deepseek-v4-pro-0813",
         "vision_model": "deepseek/deepseek-v4.1-flash", "fallback_models": ["a/b"]}
LOCAL = {"provider": "ollama", "base_url": "http://localhost:11434", "model": "qwen3:8b", "vision_model": "qwen3-vl:8b"}


@pytest.fixture()
def out(env, monkeypatch):
    monkeypatch.delenv("M2LAB_LLM_PROVIDER")
    return env / "outbox"


def _file(out):
    return json.loads((out / ".state" / "settings.json").read_text())


def test_switching_back_restores_key_and_models(out):
    save_setup(out, CLOUD)
    for away in (LOCAL, {"provider": "none"}, {"provider": "openai-compatible", "base_url": "http://other.example/v1", "model": "m"}):
        save_setup(out, away)
        s = load_settings()
        assert KEY not in s.api_key and s.fallback_models == []
        assert s.openrouter_key_hint and s.openrouter_key_saved and KEY not in json.dumps(s.public_dict())
        assert s.choices["openrouter"]["model"] == CLOUD["model"]
        save_setup(out, {"provider": "openrouter"})
        s = load_settings()
        assert (s.api_key, s.model, s.vision_model, s.fallback_models) == (KEY, CLOUD["model"], CLOUD["vision_model"], ["a/b"])
        assert s.base_url == "https://openrouter.ai/api/v1"
    save_setup(out, LOCAL)
    save_setup(out, {"provider": "openrouter"})
    save_setup(out, {"provider": "ollama"})
    s = load_settings()
    assert (s.model, s.vision_model, s.base_url) == ("qwen3:8b", "qwen3-vl:8b", "http://localhost:11434")


def test_unrelated_saves_keep_the_key(out):
    save_setup(out, CLOUD)
    save_setup(out, LOCAL)
    save_setup(out, {"learn": False})
    save_setup(out, {"provider": "ollama", "hitl": "always"})
    save_setup(out, {"provider": "openrouter", "hitl": "auto"})
    assert load_settings().api_key == KEY


def test_new_key_for_another_server_does_not_replace_the_openrouter_key(out):
    save_setup(out, CLOUD)
    save_setup(out, {"provider": "openai-compatible", "base_url": "http://a.example", "model": "m", "api_key": "other-key"})
    assert load_settings().api_key == "other-key"
    save_setup(out, {"provider": "openai-compatible", "base_url": "http://b.example"})
    assert load_settings().api_key == ""  # the address changed
    save_setup(out, {"provider": "openrouter"})
    assert load_settings().api_key == KEY


def test_environment_override_never_borrows_the_openrouter_key(out, monkeypatch):
    save_setup(out, CLOUD)
    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("M2LAB_LLM_BASE_URL", "http://other.example/v1")
    s = load_settings()
    assert s.api_key == "" and s.model == "" and s.vision_model == ""


@pytest.mark.parametrize("active", ["openrouter", "ollama"])
def test_only_delete_removes_the_key(web, out, active):  # noqa: F811
    save_setup(out, CLOUD)
    if active == "ollama":
        save_setup(out, LOCAL)
    from m2lab import spend

    spend.openrouter_key_info(KEY, fetch=lambda _k: {"data": {"usage_monthly": 1}})
    assert web.delete("/api/studio/openrouter-key").status_code == 403  # another website cannot do it
    r = web.delete("/api/studio/openrouter-key", headers=H).get_json()
    assert r["settings"]["openrouter_key_hint"] == "" and not r["settings"]["openrouter_key_saved"]
    assert KEY not in json.dumps(_file(out)) and not spend._cache
    save_setup(out, {"provider": "openrouter"})
    s = load_settings()
    assert s.api_key == "" and s.model == CLOUD["model"]


def test_backup_leaves_out_the_parked_key_and_restore_never_redirects_it(out):
    import zipfile

    save_setup(out, {"provider": "openai-compatible", "base_url": "http://other.example/v1", "model": "m"})
    elsewhere = backup.create(load_settings())
    save_setup(out, CLOUD)
    save_setup(out, LOCAL)
    with zipfile.ZipFile(backup.create(load_settings(), label="b")) as zf:
        assert KEY not in zf.read("state/settings.json").decode()
    save_setup(out, {"provider": "openrouter"})
    backup.restore(load_settings(), elsewhere)
    s = load_settings()
    assert s.base_url == "http://other.example/v1" and s.api_key == ""
    save_setup(out, {"provider": "openrouter"})
    assert load_settings().api_key == KEY


def test_local_pictures_use_the_second_model(out):
    save_setup(out, LOCAL)
    s = load_settings()
    e = eyes_settings(s)
    assert (s.model, e.model, e.base_url) == ("qwen3:8b", "qwen3-vl:8b", s.base_url)


@pytest.fixture()
def ollama():
    seen = []

    class Fake(BaseHTTPRequestHandler):
        def _send(self, data, code=200):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "/elsewhere")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            if self.path == "/api/tags":
                self._send({"models": [*({"name": n} for n in ("qwen3:8b", "qwen3-vl:8b", "nomic-embed-text")), {"name": "broken", "capabilities": ["completion"]}]})
            elif self.path == "/moved/api/tags":
                self._send({}, 302)
            elif self.path == "/lm/v1/models":
                self._send({"data": [{"id": "gemma"}]})
            else:
                self._send({}, 404)

        def do_POST(self):
            name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
            if name == "broken":
                return self._send({}, 500)
            self._send({"capabilities": {"qwen3:8b": ["completion", "tools"], "qwen3-vl:8b": ["completion", "tools", "vision"]}.get(name, ["embedding"])})

        def log_message(self, *_a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen
    srv.shutdown()


def test_list_local_models(web, out, ollama):  # noqa: F811
    url, seen = ollama
    save_setup(out, CLOUD)
    want = [{"id": "qwen3:8b", "vision": False, "tools": True}, {"id": "qwen3-vl:8b", "vision": True, "tools": True},
            {"id": "broken", "vision": False, "tools": False}]
    assert list_local(url + "/v1") == want
    assert web.post("/api/studio/local-models", headers=H, json={"base_url": url}).get_json().items() >= {"ok": True, "models": want}.items()
    assert list_local(url + "/lm/v1") == [{"id": "gemma", "vision": None, "tools": None}]
    with pytest.raises((OSError, ValueError)):
        list_local(url + "/moved")
    assert not any(auth for _p, auth in seen) and "/elsewhere" not in [p for p, _a in seen]
    assert web.post("/api/studio/local-models", headers=H, json={"base_url": "file:///etc/passwd"}).status_code == 400
    assert web.post("/api/studio/local-models", json={"base_url": url}).status_code == 403
