"""A local model's memory is given back once nobody uses it."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from m2lab import llm, local_models as lm, policy as pol
from m2lab.settings import Settings


@pytest.fixture
def server(monkeypatch):
    state = {"asked": [], "expires": "2026-01-01T00:00:00.5Z", "slow": 0.0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send({"models": [{"name": "gemma:latest", "expires_at": state["expires"]}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/generate":
                state["asked"].append(body)
                return self._send({"done": True})
            time.sleep(state["slow"])
            self._send({"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "Yes."}, "finish_reason": "stop"}]})

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(lm, "idle", lm.IdleWatch())
    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{web.server_port}", state
    web.shutdown()
    web.server_close()


def ask(url, provider="ollama"):
    base = url if provider == "ollama" else url + "/v1"
    return llm.make_model(Settings(provider=provider, base_url=base, model="gemma"), pol.load_policy()).invoke("Is it on?")


def wait_for(state, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not state["asked"]:
        time.sleep(0.02)
    return state["asked"]


def test_an_idle_model_is_unloaded_once(server, monkeypatch):
    url, state = server
    monkeypatch.setenv("M2LAB_LOCAL_IDLE_S", "0.2")
    ask(url)
    assert state["asked"] == []  # not straight after the answer
    assert wait_for(state) == [{"model": "gemma:latest", "keep_alive": 0}]
    time.sleep(0.4)
    assert len(state["asked"]) == 1


def test_a_model_at_work_is_not_unloaded(server, monkeypatch):
    url, state = server
    monkeypatch.setenv("M2LAB_LOCAL_IDLE_S", "0.2")
    ask(url)
    state["slow"] = 0.6
    ask(url)  # starts before the time is up and takes longer than it
    assert state["asked"] == []
    assert wait_for(state)


@pytest.mark.parametrize("provider, wait", [("ollama", "0"), ("openai-compatible", "0.05")])
def test_it_can_be_switched_off_and_is_only_for_ollama(server, monkeypatch, provider, wait):
    url, state = server
    monkeypatch.setenv("M2LAB_LOCAL_IDLE_S", wait)
    ask(url, provider)
    time.sleep(0.4)
    assert state["asked"] == []


@pytest.mark.parametrize("expires", ["2318-04-04T10:00:00.123456789+01:00", "9999-99-99T10:00:00Z"])
def test_a_model_meant_to_stay_loaded_is_left_alone(server, expires):
    url, state = server
    state["expires"] = expires
    assert lm.unload(url + "/v1", "gemma") is False and state["asked"] == []
    state["expires"] = "2026-01-01T00:00:00Z"
    assert lm.unload(url, "other") is False and lm.unload(url, "gemma") is True


def test_memory_is_only_reported_for_this_computer():
    assert lm.computer("http://localhost:11434")["memory_gb"] >= 1
    assert lm.computer("http://192.168.1.9:11434") == {"memory_gb": None, "mac": None}
    assert not lm.on_this_computer("http://host.docker.internal:11434")
