"""What a local model server has installed, so Settings can offer the names instead of asking for them.

Asks only for the list and each model's abilities: no prompt is sent, no model is loaded, and no key
is ever attached. Only this computer and its own network are contacted, never the internet.
Stdlib only: imported by the Flask app.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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
        names = [m["name"] for m in tags if isinstance(m, dict) and isinstance(m.get("name"), str)][:MAX_MODELS]
        deadline = time.monotonic() + 6

        def one(name: str) -> dict:
            caps = None
            if time.monotonic() < deadline:
                try:
                    caps = _fetch(root + "/api/show", {"model": name}, timeout=2.0).get("capabilities")
                except (OSError, ValueError):
                    pass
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
