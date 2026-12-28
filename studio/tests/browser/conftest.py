"""A real Studio with sample files and a real browser to look at it with.

These tests need Playwright and its Chromium, and skip themselves without them:

    pip install playwright && playwright install chromium

Studio runs in its own process with a throw-away folder and no AI provider, so nothing is sent
anywhere and nothing is paid for.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NEEDED = os.environ.get("BROWSER_TESTS") == "required"  # set in CI, where a skip would hide a broken check


SETTLED = {"done", "needs_review", "rejected", "failed", "cancelled"}


def _missing(why: str):
    (pytest.fail if NEEDED else pytest.skip)(why)


class Studio:
    def __init__(self, url: str, inbox: Path):
        self.url, self.inbox = url, inbox

    def api(self, path: str, body: dict | None = None):
        req = urllib.request.Request(
            f"{self.url}/api/studio{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-M2Lab": "1", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def job(self, name: str) -> dict:
        return next(j for j in self.api("/jobs") if j["name"].startswith(name))


@pytest.fixture(scope="session")
def studio(tmp_path_factory):
    pytest.importorskip("flask")
    data = tmp_path_factory.mktemp("studio")
    (data / "inbox").mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("M2LAB_") and k not in {"OPENROUTER_API_KEY", "HOST", "CORS_ALLOWED_ORIGINS"}}
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env.update(
        PORT=str(port), M2LAB_LLM_PROVIDER="none", M2LAB_INBOX=str(data / "inbox"), M2LAB_OUTBOX=str(data / "outbox"),
        M2LAB_GRAPH_DB=str(data / "graph.db"), INDEXER_DB=str(data / "kb" / "indexer.db"), M2LAB_POLICY=str(data / "policy.yaml"),
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9",  # nothing listens there: no call can leave
        PYTHONPATH=os.pathsep.join(filter(None, [str(ROOT / "studio"), env.get("PYTHONPATH")])),
    )
    log = data / "server.log"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, str(ROOT / "client" / "app.py")], cwd=data, env=env, stdout=out, stderr=out)
    st = Studio(f"http://127.0.0.1:{port}", data / "inbox")
    try:
        _until(lambda: st.api("/jobs") is not None, 60, proc, log)
        st.api("/samples", {})
        # every sample read, and at least one waiting for a person
        _until(lambda: (j := st.api("/jobs")) and len(j) >= 4 and any(x["status"] == "needs_review" for x in j)
               and all(x["status"] in SETTLED for x in j), 60, proc, log)
        yield st
    finally:
        proc.terminate()
        proc.wait(20)


def _until(ready, seconds: int, proc, log: Path):
    end = time.monotonic() + seconds
    why = "still busy"
    while time.monotonic() < end:
        if proc.poll() is not None:
            break
        try:
            if ready():
                return
        except OSError as e:
            why = str(e)
        time.sleep(0.3)
    raise AssertionError(f"Studio was not ready ({why}):\n{log.read_text()[-3000:]}")


@pytest.fixture(scope="package")  # not session: an open Playwright breaks later tests that use asyncio.run
def browser():
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        _missing("Playwright is not installed")
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        except Error as e:
            _missing(f"Chromium did not start: {e}")
        yield b
        b.close()


@pytest.fixture()
def open_page(browser, studio, tmp_path):
    """open_page(route, width) gives a loaded page; the test fails on any error the page reported."""
    contexts, errors = [], []

    def go(route: str, width: int, height: int = 860):
        c = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
        c.add_init_script("localStorage.setItem('m2lab.setup', 'skipped')")
        page = c.new_page()
        page.set_default_timeout(8_000)
        page.on("pageerror", lambda e: errors.append(f"{route} at {width}: {e}"))
        page.on("console", lambda m: m.type == "error" and errors.append(f"{route} at {width}: {m.text} {m.location.get('url', '')}"))
        page.on("response", lambda r: r.status >= 400 and errors.append(f"{route} at {width}: {r.status} from {r.url}"))
        contexts.append(c)
        page.goto(f"{studio.url}/studio#/{route}")
        page.wait_for_selector("#main > *")
        page.wait_for_load_state("networkidle")
        return page

    yield go
    for c in contexts:
        c.close()
    assert not errors, "\n".join(errors)
