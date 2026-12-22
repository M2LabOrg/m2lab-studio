"""What a local server really receives when a call asks for little thinking."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from m2lab import llm, policy as pol
from m2lab.settings import Settings


@pytest.fixture
def server(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = json.dumps({"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "Yes."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{web.server_port}", seen
    web.shutdown()
    web.server_close()


@pytest.mark.parametrize("provider, reasoning, sent", [
    ("ollama", {"effort": "low"}, "none"),
    ("ollama", {"enabled": False}, "none"),
    ("ollama", {"effort": "high"}, "high"),
    ("ollama", None, None),  # the reviewing agent still thinks
    ("openai-compatible", {"effort": "low"}, None),
])
def test_thinking_setting_reaches_the_local_model(server, provider, reasoning, sent):
    url, seen = server
    base = url if provider == "ollama" else url + "/v1"
    model = llm.make_model(Settings(provider=provider, base_url=base, model="m"), pol.load_policy(), reasoning=reasoning)
    assert model.invoke("Is it on?").content == "Yes."
    path, body = seen[0]
    assert path == "/v1/chat/completions"
    assert body.get("reasoning_effort") == sent
    assert body["model"] == "m" and body["temperature"] == 0
