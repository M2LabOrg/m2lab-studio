"""Pairing phones with a QR code: one-time links that expire, and a list of paired phones.

The computer's owner makes an invite in Settings → Phone. The phone scans the QR code, which opens
``/pair?t=TOKEN`` on this computer. The token works once and only for ten minutes, so a photo of the
QR code is useless later. The phone then gets its own secret (a cookie), so each phone can be seen in
Settings and unpaired. Only hashes of tokens and secrets are stored.

A paired phone stays a scanner: what it may do is decided in ``studio_routes`` (PHONE_GET, PHONE_POST).

Stdlib only, apart from ``segno`` (BSD-3-Clause, pure Python) to draw the QR code.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from pathlib import Path

INVITE_TTL = 10 * 60          # a QR code works for ten minutes
MAX_INVITES = 5               # live invites kept at once; older ones are dropped
MAX_PHONES = 20
SEEN_EVERY = 5 * 60           # how often "last used" is written, at most
COOKIE = "m2lab_phone"
COOKIE_AGE = 60 * 60 * 24 * 180

_lock = threading.Lock()
# host, optionally :port. Host is an IP address, or a name made of letters, digits, dots and dashes.
ADDRESS = re.compile(r"^(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]{1,253})(?::(\d{1,5}))?$")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


class Phones:
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "phones.json"

    # ── storage ──────────────────────────────────────────────────────────────
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        data.setdefault("invites", [])
        data.setdefault("devices", [])
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # ── invites ──────────────────────────────────────────────────────────────
    def invite(self, now: float | None = None) -> tuple[str, float]:
        """A new one-time token and when it expires."""
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(24)
        with _lock:
            data = self._load()
            live = [i for i in data["invites"] if i["expires"] > now][-(MAX_INVITES - 1):]
            live.append({"hash": _hash(token), "expires": now + INVITE_TTL})
            data["invites"] = live
            self._save(data)
        return token, now + INVITE_TTL

    def redeem(self, token: str, user_agent: str = "", now: float | None = None) -> str | None:
        """Use an invite once: returns the new phone's secret, or None if the token is wrong or expired."""
        now = time.time() if now is None else now
        if not token or len(token) > 100:
            return None
        h = _hash(token)
        with _lock:
            data = self._load()
            match = [i for i in data["invites"] if secrets.compare_digest(i["hash"], h)]
            data["invites"] = [i for i in data["invites"] if i["expires"] > now and i not in match]
            if not match or match[0]["expires"] <= now:
                self._save(data)
                return None
            return self._add(data, user_agent, now)

    def add(self, user_agent: str = "", now: float | None = None) -> str:
        """Pair a phone whose owner typed the right code: returns its own secret."""
        with _lock:
            return self._add(self._load(), user_agent, time.time() if now is None else now)

    def _add(self, data: dict, user_agent: str, now: float) -> str:
        secret = secrets.token_urlsafe(32)
        data["devices"] = (data["devices"] + [{
            "id": secrets.token_hex(6), "hash": _hash(secret), "name": device_name(user_agent),
            "paired": now, "seen": now,
        }])[-MAX_PHONES:]
        self._save(data)
        return secret

    # ── phones ───────────────────────────────────────────────────────────────
    def check(self, secret: str | None, now: float | None = None) -> bool:
        """Is this a paired phone's secret? Notes when it was last used (at most every few minutes)."""
        if not secret or len(secret) > 100:
            return False
        now = time.time() if now is None else now
        h = _hash(secret)
        data = self._load()
        for d in data["devices"]:
            if secrets.compare_digest(d["hash"], h):
                if now - d.get("seen", 0) > SEEN_EVERY:
                    with _lock:
                        fresh = self._load()
                        for x in fresh["devices"]:
                            if x["id"] == d["id"]:
                                x["seen"] = now
                        self._save(fresh)
                return True
        return False

    def devices(self) -> list[dict]:
        return [{k: d[k] for k in ("id", "name", "paired", "seen")} for d in self._load()["devices"]]

    def remove(self, device_id: str) -> bool:
        with _lock:
            data = self._load()
            keep = [d for d in data["devices"] if d["id"] != device_id]
            if len(keep) == len(data["devices"]):
                return False
            data["devices"] = keep
            self._save(data)
        return True

    def remove_all(self) -> int:
        with _lock:
            data = self._load()
            n = len(data["devices"])
            self._save({"invites": [], "devices": []})
        return n


def device_name(ua: str) -> str:
    ua = ua or ""
    kind = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android phone" if "Android" in ua
            else "Mac" if "Macintosh" in ua else "Windows computer" if "Windows" in ua else "Phone")
    browser = ("Samsung Internet" if "SamsungBrowser" in ua else "Firefox" if ("Firefox" in ua or "FxiOS" in ua)
               else "Edge" if "Edg" in ua else "Chrome" if ("Chrome" in ua or "CriOS" in ua) else "Safari" if "Safari" in ua else "")
    return f"{kind} · {browser}" if browser else kind


# ── the address the phone uses ──────────────────────────────────────────────
def clean_address(value: str) -> str | None:
    """'192.168.1.20', '192.168.1.20:5001', 'mac-mini.local' or a Tailscale address; None if it is not one."""
    v = (value or "").strip()
    v = re.sub(r"^https?://", "", v).split("/")[0]
    m = ADDRESS.match(v)
    if not m:
        return None
    if m.group(2) and not 0 < int(m.group(2)) < 65536:
        return None
    return v


def is_loopback_host(host: str) -> bool:
    name = host.rsplit(":", 1)[0].strip("[]") if not host.startswith("[") else host.split("]")[0].strip("[")
    if name.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def guess_address() -> str:
    """This computer's address on the local network, when the app runs directly on it (not in Docker)."""
    env = os.environ.get("M2LAB_LAN_ADDRESS", "").strip()
    if env:
        return env
    if Path("/.dockerenv").exists():
        return ""  # inside Docker this would be the container's own address, which phones cannot reach
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent: this only asks which interface would be used
            ip = s.getsockname()[0]
        return "" if ip.startswith("127.") else ip
    except OSError:
        return ""


def kind_of(address: str) -> str:
    host = address.rsplit(":", 1)[0] if address.count(":") == 1 else address
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return "name"
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return "tailscale"
    return "local" if ip.is_private else "public"


def qr_svg(text: str) -> str:
    import segno

    qr = segno.make(text, error="m")
    return qr.svg_inline(scale=6, border=2, dark="#1d1d1f", light="#ffffff", omitsize=True)
