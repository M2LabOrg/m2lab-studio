"""Pairing a phone with a QR code: one-time links that expire, scan-only phones, unpairing."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("flask")
pytest.importorskip("segno")

from tests.test_studio_web import H, web  # noqa: E402,F401  (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
import phone_pairing as pp  # noqa: E402

PHONE = {"REMOTE_ADDR": "192.168.1.50"}
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"


def test_invites_work_once_and_expire(tmp_path):
    ph = pp.Phones(tmp_path)
    token, expires = ph.invite(now=1000)
    assert expires == 1000 + pp.INVITE_TTL
    assert ph.redeem(token, IPHONE, now=1000 + pp.INVITE_TTL + 1) is None  # too late
    token, _ = ph.invite(now=2000)
    secret = ph.redeem(token, IPHONE, now=2001)
    assert secret and ph.check(secret, now=2002)
    assert ph.redeem(token, IPHONE, now=2003) is None  # only once
    assert ph.devices()[0]["name"] == "iPhone · Safari"
    assert token not in ph.path.read_text() and secret not in ph.path.read_text()  # only hashes are kept
    assert oct(ph.path.stat().st_mode)[-3:] == "600"
    assert ph.remove(ph.devices()[0]["id"]) and not ph.check(secret)


def test_addresses():
    assert pp.clean_address("http://192.168.1.20:5001/studio") == "192.168.1.20:5001"
    assert pp.clean_address("mac-mini.local") == "mac-mini.local"
    assert pp.clean_address("evil.com/<script>") is None or "<" not in pp.clean_address("evil.com/<script>")
    assert pp.clean_address("a b") is None and pp.clean_address("1.2.3.4:99999") is None
    assert pp.kind_of("100.101.1.2:5001") == "tailscale" and pp.kind_of("192.168.1.2") == "local"
    assert pp.kind_of("8.8.8.8:5001") == "public"
    assert pp.is_loopback_host("localhost:5001") and pp.is_loopback_host("127.0.0.1")


def test_qr_pairing_end_to_end(web, monkeypatch):  # noqa: F811
    monkeypatch.setenv("M2LAB_PHONE_ACCESS", "1")
    # this computer makes the QR code; a public address is refused, localhost too
    assert web.post("/api/studio/pairing/invite", headers=H, json={"address": "8.8.8.8:5001"}).status_code == 400
    assert web.post("/api/studio/pairing/invite", headers=H, json={"address": "localhost:5001"}).status_code == 400
    r = web.post("/api/studio/pairing/invite", headers=H, json={"address": "192.168.1.20"}).get_json()
    assert r["url"].startswith("http://192.168.1.20:5001/pair?t=") and r["qr"].startswith("<svg")
    assert web.get("/api/studio/pairing").get_json()["address"] == "192.168.1.20:5001"  # remembered

    # a phone scans it: it gets its own cookie and lands on the scanner
    path = r["url"].split("5001", 1)[1]
    got = web.get(path, environ_base=PHONE, headers={"User-Agent": IPHONE})
    assert got.status_code == 302 and got.headers["Location"].endswith("/studio#/scan")
    assert pp.COOKIE in got.headers["Set-Cookie"] and "HttpOnly" in got.headers["Set-Cookie"]
    # the same code cannot be used again
    again = web.get(path, environ_base={"REMOTE_ADDR": "192.168.1.51"})
    assert again.status_code == 401 and b"expired" in again.data

    # the phone is a scanner only, and never sees the typed code or the phone list
    assert web.get("/api/studio/state", environ_base=PHONE).status_code == 200
    seen = web.get("/api/studio/pairing", environ_base=PHONE).get_json()
    assert seen["access"] == "phone" and seen["code"] is None and "phones" not in seen
    assert web.get("/api/studio/jobs", environ_base=PHONE).status_code == 403
    assert web.post("/api/studio/pairing/invite", headers=H, environ_base=PHONE, json={"address": "192.168.1.20"}).status_code == 403
    assert web.post("/api/studio/pairing/unpair-all", headers=H, environ_base=PHONE).status_code == 403

    # this computer sees it, and can unpair it
    phones = web.get("/api/studio/pairing").get_json()["phones"]
    assert [p["name"] for p in phones] == ["iPhone · Safari"]
    old_code = web.get("/api/studio/pairing").get_json()["code"]
    out = web.post("/api/studio/pairing/unpair-all", headers=H).get_json()
    assert out["removed"] == 1 and out["code"] != old_code
    assert web.get("/api/studio/state", environ_base=PHONE).status_code == 401


def test_invite_needs_phone_access(web):  # noqa: F811
    r = web.post("/api/studio/pairing/invite", headers=H, json={"address": "192.168.1.20"})
    assert r.status_code == 409


def test_heic_photos_get_a_clear_message(web):  # noqa: F811
    import io

    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    r = web.post("/api/studio/scan/clean", headers=H, data={"photo": (io.BytesIO(heic), "IMG_0001.HEIC")},
                 content_type="multipart/form-data")
    assert r.status_code == 400 and "Most Compatible" in r.get_json()["error"]
