"""What a local model server has installed, so Settings can offer the names instead of asking for them.

Asks only for the list and each model's abilities: no prompt is sent, no model is loaded, and no key
is ever attached. Only this computer and its own network are contacted, never the internet.
Stdlib only: imported by the Flask app.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit

MAX_MODELS = 30
MAX_BYTES = 4 * 1024 * 1024

# A plain address: no user name, no query, no spaces or odd characters
_ADDRESS = re.compile(r"https?://([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?")
_TAILNET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale and other private overlays


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None  # the address the person typed is the only one contacted


_opener = urllib.request.build_opener(_NoRedirect)


def _is_near(ip: str) -> bool:
    """This computer or a private network. Link-local addresses are out: cloud servers keep their secrets there."""
    a = ipaddress.ip_address(ip.split("%")[0])
    a = getattr(a, "ipv4_mapped", None) or a
    return (a.is_private and not a.is_link_local) or (a.version == 4 and a in _TAILNET)


def check_address(base_url: str) -> str:
    """``base_url`` without a final slash, or ValueError unless it is a plain address on this computer or its network."""
    if not _ADDRESS.fullmatch(base_url):
        raise ValueError("not a plain server address")
    u = urlsplit(base_url)
    found = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)
    if not found or not all(_is_near(f[4][0]) for f in found):
        raise ValueError("not on this computer or its network")
    return base_url.rstrip("/")


_NEAR: dict[str, tuple[float, bool]] = {}


def is_near(base_url: str, keep: float = 60.0) -> bool:
    """Whether the server is on this computer or its network. A name that cannot be looked up is not. Kept for a minute."""
    now = time.monotonic()
    was = _NEAR.get(base_url)
    if was and now - was[0] < keep:
        return was[1]
    try:
        check_address(base_url)
        near = True
    except (OSError, ValueError):
        near = False
    if len(_NEAR) > 50:
        _NEAR.clear()
    _NEAR[base_url] = (now, near)
    return near


def _fetch(url: str, body: dict | None = None, timeout: float = 3.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Accept": "application/json", "Content-Type": "application/json"})
    with _opener.open(req, timeout=timeout) as r:
        data = json.loads(r.read(MAX_BYTES))
    return data if isinstance(data, dict) else {}


def list_local(base_url: str) -> list[dict]:
    """``[{"id", "vision", "tools"}]``; an ability is None when the server does not say.

    Raises OSError or ValueError when ``base_url`` is not local, or no model server answers there."""
    base = check_address(base_url)
    root = base[:-3] if base.endswith("/v1") else base
    try:
        tags = _fetch(root + "/api/tags").get("models")
    except (OSError, ValueError):
        tags = None
    if isinstance(tags, list):
        listed = {m["name"]: m.get("capabilities") for m in tags if isinstance(m, dict) and isinstance(m.get("name"), str)}
        names = [m["name"] for m in tags if isinstance(m, dict) and isinstance(m.get("name"), str)][:MAX_MODELS]
        deadline = time.monotonic() + 6

        def one(name: str) -> dict:
            caps = None
            if time.monotonic() < deadline:
                try:
                    caps = _fetch(root + "/api/show", {"model": name}, timeout=2.0).get("capabilities")
                except (OSError, ValueError):
                    pass
            if not isinstance(caps, list):
                caps = listed.get(name)  # newer servers say it in the list too
            known = isinstance(caps, list)
            if known and "completion" not in caps:
                return {}  # an embedding model cannot read or answer
            return {"id": name, "vision": "vision" in caps if known else None, "tools": "tools" in caps if known else None}

        with ThreadPoolExecutor(4) as pool:
            return [m for m in pool.map(one, names) if m]
    data = _fetch(base + "/models").get("data")
    if not isinstance(data, list):
        raise ValueError("not a model server")
    return [{"id": m["id"], "vision": None, "tools": None}
            for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)][:MAX_MODELS]


def on_this_computer(base_url: str) -> bool:
    try:
        host = urlsplit(base_url).hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def computer(base_url: str) -> dict:
    """The memory in GB and the system of the computer that runs the models, or None when it is another one."""
    if not on_this_computer(base_url):
        return {"memory_gb": None, "mac": None}
    try:
        gb = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30)
    except (AttributeError, OSError, ValueError):
        gb = None
    return {"memory_gb": gb if gb and gb > 0 else None, "mac": sys.platform == "darwin"}


# ── giving the memory back ──
def idle_seconds() -> float:
    """Seconds without a question before Studio unloads a model from Ollama (M2LAB_LOCAL_IDLE_S, 0 leaves it to Ollama)."""
    try:
        return max(0.0, float(os.environ.get("M2LAB_LOCAL_IDLE_S", "120")))
    except ValueError:
        return 120.0


def unload(base_url: str, model: str) -> bool:
    """Ask Ollama to unload a model that sits idle. One that was set to stay loaded for longer is left alone."""
    try:
        root = check_address(base_url)
        root = root[:-3] if root.endswith("/v1") else root
        names = {model, f"{model}:latest"}
        loaded = next((m for m in _fetch(root + "/api/ps").get("models") or [] if isinstance(m, dict) and m.get("name") in names), None)
        if not loaded or _stays(str(loaded.get("expires_at") or "")):
            return False
        _fetch(root + "/api/generate", {"model": loaded["name"], "keep_alive": 0}, timeout=10.0)
        return True
    except (OSError, ValueError):
        return False  # Ollama unloads it by itself later


def _stays(expires_at: str) -> bool:
    """Whether the person told Ollama to keep models for longer than its usual 5 minutes."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$", expires_at)
    if not m:
        return False
    try:
        left = datetime.fromisoformat(m[1] + m[2].replace("Z", "+00:00")) - datetime.now(timezone.utc)
    except (ValueError, OverflowError):
        return True  # a date too far away to count
    return left.total_seconds() > 330


class IdleWatch:
    """Counts the calls to each local model, and unloads a model once it has been quiet for a while."""

    def __init__(self):
        self._lock, self._busy, self._timers = threading.Lock(), {}, {}

    def started(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._busy[key] = self._busy.get(key, 0) + 1
            timer = self._timers.pop(key, None)
        if timer:
            timer.cancel()

    def ended(self, key: tuple[str, str]) -> None:
        wait = idle_seconds()
        with self._lock:
            self._busy[key] = max(0, self._busy.get(key, 0) - 1)
            if self._busy[key] or not wait:
                return
            old = self._timers.pop(key, None)
            if old:
                old.cancel()
            timer = self._timers[key] = threading.Timer(wait, self._quiet, (key,))
            timer.daemon = True
            timer.start()

    def _quiet(self, key: tuple[str, str]) -> None:
        with self._lock:
            if self._busy.get(key):
                return
            self._timers.pop(key, None)
        unload(*key)


idle = IdleWatch()
