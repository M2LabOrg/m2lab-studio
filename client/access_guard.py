"""Who may talk to this app: host names, cross-site requests, and when pairing is needed.

Stdlib and Flask only, so the classic chat keeps these checks even when the
Studio (and its agent runtime) cannot be loaded.

* Host header: only localhost, IP literals, ``*.local`` or names in
  ``M2LAB_ALLOWED_HOSTS`` (defeats DNS rebinding).
* Cross-site writes: a browser request that changes something must come from
  this app's own pages. Browsers say where a request comes from (``Origin``,
  ``Sec-Fetch-Site``); a request another website starts is refused.
* Pairing: needed for every client that is not this computer whenever the app
  can be reached from the network (phone access on, or bound beyond loopback).
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from urllib.parse import urlsplit

_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def host_allowed(host: str) -> bool:
    """Defeat DNS rebinding: only localhost, IP literals, *.local or names you allow."""
    name = (host or "").rsplit(":", 1)[0] if not (host or "").startswith("[") else host.split("]")[0] + "]"
    name = name.lower()
    if name in _LOCAL_NAMES or name.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(name.strip("[]"))
        return True
    except ValueError:
        pass
    extra = {h.strip().lower() for h in os.environ.get("M2LAB_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return name in extra


def is_local(addr: str | None) -> bool:
    try:
        return ipaddress.ip_address(addr or "").is_loopback
    except ValueError:
        return False


def phone_access_enabled() -> bool:
    return os.environ.get("M2LAB_PHONE_ACCESS", "0") == "1"


def _is_loopback_bind(addr: str) -> bool:
    addr = (addr or "").strip().strip("[]")
    if addr.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False  # a host name or anything odd: assume it is reachable from the network


def exposed_beyond_loopback() -> bool:
    """Can other devices reach this app?

    Docker publishes the container's port on ``BIND_ADDRESS`` (passed in as
    ``M2LAB_PUBLISHED_ON``); inside the container the app always listens on
    0.0.0.0, so that address is the one that counts. Without Docker, ``HOST``
    is where the app listens.
    """
    published = os.environ.get("M2LAB_PUBLISHED_ON")
    if published is not None and published.strip():
        return not _is_loopback_bind(published)
    return not _is_loopback_bind(os.environ.get("HOST", "127.0.0.1"))


def pairing_required() -> bool:
    return phone_access_enabled() or exposed_beyond_loopback()


def _allowed_origins() -> set[str]:
    return {o.strip().rstrip("/").lower() for o in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()}


def cross_site(method: str, headers, host: str) -> bool:
    """True when a browser sent this state-changing request from another site.

    Requests without these headers (curl, scripts on this computer) are not
    cross-site requests a web page can forge, so they are let through.
    """
    if (method or "GET").upper() in SAFE_METHODS:
        return False
    site = (headers.get("Sec-Fetch-Site") or "").lower()
    if site and site not in {"same-origin", "none"}:
        return True
    origin = headers.get("Origin")
    if origin is None:
        return False
    origin = origin.strip()
    if origin.lower() == "null":
        return True
    if origin.rstrip("/").lower() in _allowed_origins():
        return False
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:
        return True
    return netloc.lower() != (host or "").lower()


class FailureLimiter:
    """Counts failed attempts (wrong pairing codes) per client and in total."""

    def __init__(self, per_client: int = 10, total: int = 50, window: float = 15 * 60):
        self.per_client, self.total, self.window = per_client, total, window
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, now: float) -> None:
        for k in list(self._fails):
            self._fails[k] = [t for t in self._fails[k] if now - t < self.window]
            if not self._fails[k]:
                del self._fails[k]

    def blocked(self, client: str) -> bool:
        now = time.monotonic()
        with self._lock:
            self._recent(now)
            return (len(self._fails.get(client, [])) >= self.per_client
                    or sum(len(v) for v in self._fails.values()) >= self.total)

    def fail(self, client: str) -> None:
        with self._lock:
            self._fails.setdefault(client, []).append(time.monotonic())

    def reset(self) -> None:
        with self._lock:
            self._fails.clear()


def install_minimal(app) -> None:
    """Checks for the classic chat when the Studio could not be loaded.

    Without the Studio there is no pairing, so other devices are refused
    outright whenever the app can be reached from the network.
    """
    from flask import make_response, request

    @app.before_request
    def _minimal_guard():
        if not host_allowed(request.host):
            return make_response("Unknown host name. Add it to M2LAB_ALLOWED_HOSTS if you use one.", 403)
        if pairing_required() and not is_local(request.remote_addr):
            return make_response("This app only answers this computer.", 403)
        if cross_site(request.method, request.headers, request.host):
            return make_response("Requests from other websites are not allowed.", 403)
        return None

    inner = app.wsgi_app

    def wsgi(environ, start_response):
        if environ.get("PATH_INFO", "").startswith("/socket.io"):
            if not host_allowed(environ.get("HTTP_HOST", "")) or (
                    pairing_required() and not is_local(environ.get("REMOTE_ADDR"))):
                start_response("403 Forbidden", [("Content-Type", "text/plain")])
                return [b"Not allowed."]
        return inner(environ, start_response)

    app.wsgi_app = wsgi
