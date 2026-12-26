"""Who may talk to this app: host names, cross-site requests, and when pairing is needed.

Stdlib only, so the checks can be tested without the agent runtime.

* Host header: only localhost, IP literals, ``*.local`` or names in
  ``M2LAB_ALLOWED_HOSTS`` (defeats DNS rebinding). For a client that needs no
  pairing, the only ``*.local`` name is this computer's own.
* Cross-site requests: a browser request that changes something, or reads the
  API, must come from this app's own pages. Browsers say where a request comes
  from (``Origin``, ``Sec-Fetch-Site``); one another website starts is refused.
* Pairing: needed for every client that is not this computer. A request that a
  proxy passed on is never this computer, whatever address it arrives from.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
from urllib.parse import urlsplit

_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


# A proxy (Tailscale Serve, nginx, a tunnel) connects from this computer and adds one of these to say who really asks.
_PASSED_ON = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-Ip", "Via",
              "Cf-Connecting-Ip", "Tailscale-User-Login")


def _own_name(name: str) -> bool:
    return name.removesuffix(".local") == socket.gethostname().lower().removesuffix(".local")


def host_allowed(host: str, unpaired: bool = False) -> bool:
    """Defeat DNS rebinding: only localhost, IP literals, *.local or names you allow.

    Any device on a network can answer to a ``.local`` name. That is harmless for a client that has to be
    paired (its cookie belongs to the real name), so ``unpaired`` clients get this computer's own name only.
    """
    name = (host or "").rsplit(":", 1)[0] if not (host or "").startswith("[") else host.split("]")[0] + "]"
    name = name.lower()
    if name in _LOCAL_NAMES or (name.endswith(".local") and (not unpaired or _own_name(name))):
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


def passed_on(headers) -> bool:
    """Did a proxy pass this request on for somebody else?"""
    return any(headers.get(h) for h in _PASSED_ON)


def needs_pairing(remote_addr: str | None, headers) -> bool:
    """Is this client anyone but the person at this computer?

    Docker is the one case where this computer's own browser has another address: when the port is published on
    this computer alone (``M2LAB_PUBLISHED_ON``), nobody else can be behind that address.
    """
    if passed_on(headers):
        return True
    if is_local(remote_addr):
        return False
    return pairing_required() or not os.environ.get("M2LAB_PUBLISHED_ON", "").strip()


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


def cross_site_read(headers) -> bool:
    """True when a page of another website, or another app on this computer, reads the API behind the person's back.

    A link the person clicks is let through: the other page cannot see what it opens.
    """
    if (headers.get("Sec-Fetch-Site") or "").lower() not in {"cross-site", "same-site"}:
        return False
    return not (headers.get("Sec-Fetch-Mode") == "navigate" and headers.get("Sec-Fetch-Dest") == "document")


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
