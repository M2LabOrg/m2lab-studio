"""M2Lab Studio web API and page, mounted on the Flask app in app.py.

The Studio is a calm, mobile-friendly workspace on top of the inbox agent:
drop files, watch the agent work, approve, ask questions, explore the graph,
tweak recipes and policies. ``/`` redirects here.

Security
* Bound to localhost by default (see app.py). Whenever other devices can reach the
  app (phone access, or bound beyond loopback) every request that does not come
  from this machine needs pairing, and wrong codes are rate limited. A paired phone
  can only scan (PHONE_GET, PHONE_POST); the owner code gives full access.
* Requests from another website are refused (Origin / Sec-Fetch-Site, see
  access_guard), and Studio writes also need the ``X-M2Lab: 1`` header
  (browsers cannot send custom headers cross-site without CORS, which is off).
* Uploads: safe file names, type allow-list, size limit, never executed.
* Downloads: only known result files inside the job's own folder.
* The API key is write-only: it is never sent back to the browser.
"""

from __future__ import annotations

import errno
import hmac
import json
from datetime import datetime, timezone
import logging
import os
import re
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path

from flask import Blueprint, abort, jsonify, make_response, redirect, render_template, request, send_from_directory
from werkzeug.utils import secure_filename

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "studio"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # access_guard, next to this file

from m2lab import connections as cx, policy as pol  # noqa: E402  (stdlib-only modules)
from m2lab import recipes as rec  # noqa: E402
from m2lab.graph_store import GraphStore  # noqa: E402
from m2lab.ledger import BUSY, Ledger  # noqa: E402
from m2lab.paths import inside  # noqa: E402
from m2lab.settings import ALLOWED_EXTENSIONS, PRODUCT_NAME, delete_openrouter_key, load_settings, save_setup  # noqa: E402

log = logging.getLogger("m2lab.studio")
bp = Blueprint("studio", __name__)

JOB_ID = re.compile(r"^[\w.-]{1,120}$")
PREVIEW = re.compile(r"^previews/F\d+_?-?p\d+\.png$|^previews/F\d+-p\d+\.png$")
RESULT_FILES = {"report.md", "extraction.xlsx", "result.json"}
FORECAST_FILE = re.compile(r"^forecast/F\d{1,4}/(forecast-report\.(md|html)|forecast\.(xlsx|json|svg)|model-comparison\.svg|scenarios\.svg)$")
# Generated forecast pages and charts: inline styles only, never scripts, never other origins
FORECAST_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
# Originals the browser may show inline in the review viewer (never html/svg/xml: they can carry scripts)
INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}
VIEW_KIND = {"pdf", "image"}
_watcher_started = False


def S():
    return load_settings()


def ledger() -> Ledger:
    return Ledger(S().ledger_db)


# ── access control ──────────────────────────────────────────────────────────
# The checks themselves live in access_guard (stdlib only, tested on their own).
from access_guard import FailureLimiter, cross_site, cross_site_read, host_allowed as _host_allowed  # noqa: E402
from access_guard import needs_pairing, pairing_required, phone_access_enabled  # noqa: E402,F401
import phone_pairing as pp  # noqa: E402
import extensions  # noqa: E402

_pair_failures = FailureLimiter()


def _secret_file(name: str, nbytes: int) -> str:
    path = S().state_dir / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:  # never readable by anyone else, not even for a moment
            with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as fh:
                fh.write(secrets.token_hex(nbytes).upper())
        except FileExistsError:
            pass  # another request made it first
    return path.read_text().strip()


def _pairing_code() -> str:
    """For phones and tablets: scanning only (see PHONE_GET and PHONE_POST)."""
    return _secret_file("pairing-code", 4)


def _owner_code() -> str:
    """For your own computer's browser when it arrives over the network (Docker with phone access):
    full access, like localhost. Never shown to a phone."""
    return _secret_file("owner-code", 8)


def _same_secret(given: str | None, secret: str) -> bool:
    # bytes: compare_digest raises TypeError on non-ASCII text, which would be a 500 for any odd cookie
    return bool(given) and hmac.compare_digest(given.encode("utf-8", "replace"), secret.encode("utf-8", "replace"))


def _phones() -> pp.Phones:
    return pp.Phones(S().state_dir)


def access_level() -> str:
    """'owner' (this computer), 'phone' (a paired device: scanning only) or '' (not paired)."""
    if not needs_pairing(request.remote_addr, request.headers):
        return "owner"
    if _same_secret(request.cookies.get("m2lab_pair"), _owner_code()):
        return "owner"
    phone = request.cookies.get(pp.COOKIE)
    return "phone" if phone and _phones().check(phone) else ""


# The largest request each part of Studio may be sent. Restoring a backup has its own limits (see m2lab.backup).
MAX_JSON = 10 * 1024 * 1024
MAX_EXTENSION = 300 * 1024 * 1024


def _body_limit(level: str) -> int | None:
    if request.blueprint != bp.name:
        return MAX_EXTENSION
    if request.endpoint == f"{bp.name}.restore_stage":
        return None
    if request.mimetype == "multipart/form-data":
        return S().max_file_mb * 1024 * 1024 * (2 if level == "phone" else 5)
    return MAX_JSON


# A paired phone is a scanner: it can send in pages and receipts, and nothing else. It cannot read
# results, ask about files, approve, or change settings, so a lost phone or a leaked pairing link
# exposes none of your documents and cannot change where they go.
PHONE_GET = re.compile(r"^/(|studio/?|studio/manifest\.webmanifest|studio/sw\.js|favicon\.ico|pair|static/studio/.+"
                       r"|api/studio/(state|pairing|scan/sample-photos/\d+))$")
PHONE_POST = {"/api/studio/scan", "/api/studio/scan/clean"}
PHONE_NOTE = ("A paired phone can only scan. Results, questions and settings are on the computer "
              "that runs M2Lab Studio.")


def _phone_may(path: str, method: str) -> bool:
    if method in {"GET", "HEAD", "OPTIONS"}:
        return bool(PHONE_GET.match(path))
    return method == "POST" and path in PHONE_POST


@bp.before_app_request
def _guard():
    remote = needs_pairing(request.remote_addr, request.headers)
    if not _host_allowed(request.host, unpaired=not remote):
        return make_response("Unknown host name. Add it to M2LAB_ALLOWED_HOSTS if you use one.", 403)
    level = "owner"
    if remote:  # every request that is not from this computer itself must be paired
        request.max_content_length = MAX_JSON  # until we know who it is
        if request.path.startswith("/pair") or request.path in {"/studio/manifest.webmanifest", "/studio/sw.js", "/favicon.ico"} \
                or request.path.startswith("/static/studio/"):
            return None
        level = access_level()
        if not level:
            _owner_code(), _pairing_code()  # the answer names these files, so they must be there
            return make_response(
                "This M2Lab Studio needs pairing. Open /pair?code=CODE. The code is in Settings → Phone on the "
                "computer, in the app log, and in outbox/.state/ (pairing-code for a phone, owner-code for your own "
                "computer).", 401)
        if level == "phone" and not _phone_may(request.path, request.method):
            if request.path.startswith("/api/"):
                return make_response(jsonify({"error": PHONE_NOTE, "ok": False}), 403)
            return make_response(PHONE_NOTE + " Open /studio#/scan.", 403)
    # Another website must not be able to change anything here, or to use the API from its own pages.
    if cross_site(request.method, request.headers, request.host) \
            or (request.path.startswith(("/api/", "/ext/")) and cross_site_read(request.headers)):
        return make_response("Requests from other websites are not allowed.", 403)
    request.max_content_length = _body_limit(level)
    # CSRF guard for the Studio API
    if request.path.startswith("/api/studio/") and request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.headers.get("X-M2Lab") != "1":
            abort(403)
    return None


@bp.after_app_request
def _headers(resp):
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if request.path.startswith("/api/studio/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@bp.app_errorhandler(413)
def _too_large(_exc):
    return make_response(jsonify({"error": "This is too large to send to Studio.", "ok": False}), 413)


def _pair_page(title: str, text: str, status: int):
    """A small page the phone can read (it arrives here from the camera, not from the Studio)."""
    from markupsafe import escape

    html = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{escape(title)}</title><style>body{{font:17px/1.45 '
            f'-apple-system,system-ui,sans-serif;margin:0;padding:32px 22px;color:#1d1d1f;background:#fbfaf7}}'
            f'h1{{font-size:24px;margin:0 0 10px}}p{{color:#55534e}}</style></head><body><h1>{escape(title)}</h1>'
            f'<p>{escape(text)}</p></body></html>')
    resp = make_response(html, status)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _pair_phone(secret: str):
    resp = redirect("/studio#/scan")
    resp.set_cookie(pp.COOKIE, secret, max_age=pp.COOKIE_AGE, httponly=True, samesite="Lax")
    return resp


@bp.route("/pair")
def pair():
    who = request.remote_addr or "?"
    if _pair_failures.blocked(who):
        return _pair_page("Pairing paused", "Too many wrong tries from this device. Wait 15 minutes and try again.", 429)
    token = (request.args.get("t") or "").strip()
    if token:  # from the QR code in Settings → Phone: works once, for ten minutes
        secret = _phones().redeem(token, request.headers.get("User-Agent", ""))
        if not secret:
            _pair_failures.fail(who)
            return _pair_page("This QR code has expired",
                              "Each QR code works once and only for ten minutes. On the computer, open Settings → Phone "
                              "and press Show a new QR code, then scan it again.", 401)
        return _pair_phone(secret)
    code = (request.args.get("code") or "").strip().upper()
    if _same_secret(code, _pairing_code()):  # the typed code pairs the phone; it is not itself a way in
        if access_level() == "phone":
            return redirect("/studio#/scan")  # paired already
        return _pair_phone(_phones().add(request.headers.get("User-Agent", "")))
    if not _same_secret(code, _owner_code()):  # the owner code is for this computer's own browser
        _pair_failures.fail(who)
        return make_response("Wrong pairing code.", 401)
    resp = redirect("/studio")
    resp.set_cookie("m2lab_pair", code, max_age=60 * 60 * 24 * 90, httponly=True, samesite="Strict")
    return resp


# ── page + PWA ──────────────────────────────────────────────────────────────
PAGE_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


@bp.route("/studio")
@bp.route("/studio/")
def studio_page():
    ext = extensions.pages() if access_level() == "owner" else []  # extension pages are for the owner only
    resp = make_response(render_template("studio.html", product=PRODUCT_NAME, asset_v=_asset_version(), ext=ext))
    resp.headers["Content-Security-Policy"] = PAGE_CSP
    return resp


def _asset_version() -> str:
    """Changes whenever studio.js or studio.css change, so an updated Studio never runs yesterday's page code."""
    base = Path(__file__).parent / "static" / "studio"
    stamp = 0
    for name in ("studio.js", "studio.css", "fcchart.js", "theme.js"):
        try:
            stamp = max(stamp, int((base / name).stat().st_mtime))
        except OSError:
            pass
    return str(stamp)


ICON_V = "20261212"  # change with the icon files so browsers fetch them again


@bp.route("/favicon.ico")
def favicon():
    return send_from_directory(Path(__file__).parent / "static" / "studio", "favicon.ico", max_age=86400)


@bp.route("/studio/manifest.webmanifest")
def manifest():
    data = {
        "name": PRODUCT_NAME, "short_name": PRODUCT_NAME.split()[0], "start_url": "/studio", "display": "standalone",
        "background_color": "#fbfbfd", "theme_color": "#fbfbfd",
        "icons": [{"src": f"/static/studio/icon.svg?v={ICON_V}", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                  {"src": f"/static/studio/icon-plate.svg?v={ICON_V}", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"},
                  {"src": f"/static/studio/icon-512.png?v={ICON_V}", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                  {"src": f"/static/studio/icon-180.png?v={ICON_V}", "sizes": "180x180", "type": "image/png"}],
    }
    resp = make_response(json.dumps(data))
    resp.headers["Content-Type"] = "application/manifest+json"
    return resp


@bp.route("/studio/sw.js")
def service_worker():
    resp = send_from_directory(Path(__file__).parent / "static" / "studio", "sw.js")
    resp.headers["Service-Worker-Allowed"] = "/studio"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ── state + first-run setup ─────────────────────────────────────────────────
@bp.route("/api/studio/state")
def state():
    s = S()
    if access_level() == "phone":  # a scanner: no settings, counts or policy
        return jsonify({"product": PRODUCT_NAME, "access": "phone", "setup_done": True,
                        "phone_access": phone_access_enabled(), "scan": _scan_state(s)})
    lg = Ledger(s.ledger_db)
    p = pol.load_policy()
    answers = {w: mine.describe_model() for w in ("ask", "review") if (mine := cx.pick(s, w)) is not s}  # a connection of an extension
    setup_done = s.settings_file.exists() or bool(os.environ.get("OPENROUTER_API_KEY")) or bool(answers)
    return jsonify({
        "product": PRODUCT_NAME,
        "settings": s.public_dict(),
        "setup_done": setup_done,
        "answers": answers,
        "stats": lg.stats(),
        "graph": GraphStore(s.graph_db).stats(),
        "policy": {"mode": p["mode"], "zdr": p["openrouter"].get("zdr"), "data_collection": p["openrouter"].get("data_collection")},
        "watcher": _watcher_started,
        "phone_access": phone_access_enabled(),
        "access": access_level(),
        "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
        "scan": _scan_state(s),
        "extensions": [{"route": x["route"], "label": x["label"]} for x in extensions.pages()]
        if access_level() == "owner" else [],
    })


def _scan_state(s) -> dict:
    try:
        from m2lab.expenses import Expenses
        from m2lab.scan import ocr_available

        trips = [{"slug": t["slug"], "name": t["name"], "count": t["count"]} for t in Expenses(s.expenses_db).trips()]
        return {"ocr": ocr_available(), "trips": trips}
    except Exception:  # never break the page for the scanner
        return {"ocr": False, "trips": []}


@bp.route("/api/studio/setup", methods=["POST"])
def setup():
    data = request.get_json(force=True, silent=True) or {}
    provider = data.get("provider", "none")
    if provider not in {"openrouter", "ollama", "openai-compatible", "none"}:
        return jsonify({"error": "Unknown provider"}), 400
    clean = {"provider": provider}
    for k in ("model", "base_url", "hitl"):
        if isinstance(data.get(k), str):
            clean[k] = data[k].strip()[:300]
    if isinstance(data.get("api_key"), str) and data["api_key"].strip():
        clean["api_key"] = data["api_key"].strip()[:300]
    for k in ("redact", "vision"):
        if isinstance(data.get(k), bool):
            clean[k] = data[k]
    if isinstance(data.get("inbox"), str) and data["inbox"].strip():
        inbox = Path(os.path.expanduser(data["inbox"].strip()))
        if not inbox.is_absolute():
            return jsonify({"error": "Use a full folder path, for example /Users/you/Documents/Inbox"}), 400
        clean["inbox"] = str(inbox)
    if clean.get("base_url") and not re.match(r"^https?://", clean["base_url"]):
        return jsonify({"error": "The server address must start with http:// or https://"}), 400
    note = ""
    if provider == "openrouter" and clean.get("model"):
        from m2lab import models as om

        typed = clean["model"]
        found, _src = om.list_models(S().outbox) if _catalog_allowed() else ([], "off")
        if found:
            mid, sugg = om.resolve(typed, found)
            if not mid:
                return jsonify({"error": om.explain(typed, sugg), "suggestions": sugg}), 400
            if om.is_batch(typed) or typed.lower().endswith("(batch)"):
                note = f"Saved as {mid}, the normal version: batch models can take hours to answer."
            elif mid != typed:
                note = f"Saved as {mid}."
            clean["model"] = mid
        elif not om.ID_SHAPE.match(typed):
            return jsonify({"error": om.explain(typed, [])}), 400
    if isinstance(data.get("vision_model"), str):
        eyes = data["vision_model"].strip()[:300]
        if eyes and provider == "openrouter":
            from m2lab import models as om

            found, _src = om.list_models(S().outbox) if _catalog_allowed() else ([], "off")
            if found:
                mid, sugg = om.resolve(eyes, found)
                if not mid:
                    return jsonify({"error": "Eyes model: " + om.explain(eyes, sugg), "suggestions": sugg}), 400
                hit = next((m for m in found if m["id"] == mid), {})
                if hit and not hit.get("vision"):
                    return jsonify({"error": f"{hit.get('name', mid)} reads text only, so it cannot be the eyes model. "
                                             "Pick a model marked Sees images."}), 400
                eyes = mid
            elif not om.ID_SHAPE.match(eyes):
                return jsonify({"error": "Eyes model: " + om.explain(eyes, [])}), 400
        clean["vision_model"] = eyes
    if data.get("agent_mode") in ("single", "parallel", "swarm"):
        clean["agent_mode"] = data["agent_mode"]
    if isinstance(data.get("fallback_models"), list):
        fb = [str(x).strip()[:300] for x in data["fallback_models"] if str(x).strip()][:3]
        if fb and provider == "openrouter":
            from m2lab import models as om

            found, _src = om.list_models(S().outbox) if _catalog_allowed() else ([], "off")
            main_id = clean.get("model") or S().model
            main = next((m for m in found if m["id"] == main_id), {})
            checked, pricier = [], []
            for typed in fb:
                if found:
                    mid, sugg = om.resolve(typed, found)
                    if not mid:
                        return jsonify({"error": "Backup model: " + om.explain(typed, sugg), "suggestions": sugg}), 400
                    hit = next((m for m in found if m["id"] == mid), {})
                    # a fallback keeps a review going; it must not raise the bill: same price or cheaper only
                    if main and hit and main.get("in_price") is not None and hit.get("in_price") is not None and (
                            hit["in_price"] > main["in_price"] or (hit.get("out_price") or 0) > (main.get("out_price") or 0)):
                        pricier.append(hit.get("name", mid))
                        continue
                    typed = mid
                elif not om.ID_SHAPE.match(typed):
                    return jsonify({"error": "Backup model: " + om.explain(typed, [])}), 400
                if typed != main_id and typed not in checked:
                    checked.append(typed)
            fb = checked
            if pricier:  # left out, not refused: a new main model must not block saving
                note = (note + " " if note else "") + (
                    f"Left out as backup: {', '.join(pricier)}, because it would cost more than your main model.")
        clean["fallback_models"] = fb if provider == "openrouter" else []
    save_setup(S().outbox, clean)
    if _inbox_ref is not None:  # the embedded worker picks up the new model, review and privacy settings
        _inbox_ref.reload_settings()
    return jsonify({"ok": True, "note": note, "settings": S().public_dict()})


@bp.route("/api/studio/openrouter-key", methods=["DELETE"])
def forget_openrouter_key():
    """The saved key stays through every switch of provider; this is how the person removes it."""
    from m2lab.spend import forget_key_info

    delete_openrouter_key(S().outbox)
    forget_key_info()
    if _inbox_ref is not None:
        _inbox_ref.reload_settings()
    return jsonify({"ok": True, "settings": S().public_dict()})


@bp.route("/api/studio/local-models", methods=["POST"])
def local_models():
    """The models installed on a local server. A POST, so another website cannot trigger it."""
    from m2lab.local_models import computer, list_local

    url = (request.get_json(force=True, silent=True) or {}).get("base_url")
    if not isinstance(url, str) or not re.match(r"^https?://", url.strip()):
        return jsonify({"error": "The server address must start with http:// or https://"}), 400
    url = url.strip()[:300]
    try:
        return jsonify({"ok": True, "models": list_local(url), **computer(url)})
    except (OSError, ValueError):
        return jsonify({"ok": False, "models": [], **computer(url)})


def _catalog_allowed() -> bool:
    """Fetching the public model list sends no user data, but "No AI at all" means no calls."""
    try:
        return pol.load_policy().get("mode") != "offline"
    except Exception:
        return True


@bp.route("/api/studio/models")
def openrouter_models():
    """OpenRouter's public model list (names, IDs, prices), cached for a day."""
    from m2lab import models as om

    if not _catalog_allowed():
        return jsonify({"models": [], "source": "off"})
    found, src = om.list_models(S().outbox, refresh=request.args.get("refresh") == "1")
    return jsonify({"models": found, "source": src})


@bp.route("/api/studio/test-model", methods=["POST"])
def test_model():
    """Send a tiny prompt through the gateway to check the connection."""
    s = S()
    if not s.agent_enabled:
        return jsonify({"ok": False, "message": "No model connected yet."})
    p = pol.load_policy()
    d = pol.decide(p, s.provider, s.model, base_url=s.base_url)
    if not d.allowed:
        return jsonify({"ok": False, "message": f"Blocked by your policy: {d.reason}"})
    try:
        from m2lab.llm import gated_invoke

        out = gated_invoke(s, p, "Reply with the single word: ready", purpose="connection-test", max_tokens=8)
        return jsonify({"ok": True, "message": f"Connected to {s.describe_model()}: {str(out.content)[:40]}"})
    except Exception as exc:
        msg = pol.scrub(str(exc))[:200]
        if s.provider == "openrouter" and "valid model" in msg.lower():
            from m2lab.models import EXAMPLE_ID

            msg = (f"{s.model} is not an OpenRouter model ID. Pick a model from the list in Settings, "
                   f"or use an ID such as {EXAMPLE_ID}.")
        return jsonify({"ok": False, "message": f"Could not reach the model: {msg}"})


# ── jobs ────────────────────────────────────────────────────────────────────
def _job_dir(job_id: str) -> Path:
    if not JOB_ID.match(job_id):
        abort(404)
    d = (S().outbox / job_id).resolve()
    if not d.is_relative_to(S().outbox.resolve()):
        abort(404)
    return d


@bp.route("/api/studio/jobs")
def jobs():
    rows = ledger().list_jobs(limit=max(1, min(500, request.args.get("limit", 100, type=int) or 100)))
    for r, pid in zip(rows, projects().projects_for_paths([r.get("source", "") for r in rows])):
        r["project"] = pid
    pid = request.args.get("project")
    if pid and pid != "all":
        rows = [r for r in rows if r["project"] == pid]
    outbox = S().outbox
    for r in rows:
        r["doc"] = _doc_card(r["id"], outbox)
    return jsonify(rows)


_DOC_CARDS: dict[str, tuple[float, dict]] = {}


def _doc_card(job_id: str, outbox: Path) -> dict:
    """What the inbox shows for a job's file: its own title, page count and a first-page thumbnail.

    Read from the job's result (or what was read while waiting for review), cached until that file changes."""
    if not JOB_ID.match(job_id):
        return {}
    d = outbox / job_id
    src = next((d / n for n in ("result.json", "pending.json") if (d / n).exists()), None)
    if src is None:
        return {}
    try:
        mtime = src.stat().st_mtime
    except OSError:
        return {}
    hit = _DOC_CARDS.get(job_id)
    if hit and hit[0] == mtime:
        return hit[1]
    files, _ = _job_files(d)
    card: dict = {"files": len(files)}
    if files:
        f = files[0]
        title = str((f.get("metadata") or {}).get("Title") or "").strip()
        if len(files) == 1 and 4 <= len(title) <= 160 and not re.search(r"\.(pdf|docx?|odt|tex|dvi|xlsx?|ods)$|^untitled|^microsoft word", title, re.I):
            card["title"] = title
        card["kind"] = f.get("kind") or ""
        card["pages"] = f.get("page_count") or 0
        prev = (f.get("previews") or [None])[0]
        if prev and not str(prev).startswith(("/", "..")):
            card["thumb"] = prev
    if len(_DOC_CARDS) > 2000:
        _DOC_CARDS.clear()
    _DOC_CARDS[job_id] = (mtime, card)
    return card


# ── projects, chats and their history (kept on this computer only) ───────────
def projects():
    from m2lab.projects import Projects

    s = S()
    return Projects(s.state_dir / "projects.db", s.inbox)


def _bool(v, default=None):
    return default if v is None else bool(v) if isinstance(v, bool) else str(v).lower() in {"1", "true", "yes", "on"}


@bp.route("/api/studio/projects")
def projects_list():
    return jsonify(projects().list())


@bp.route("/api/studio/projects", methods=["POST"])
def projects_create():
    data = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(projects().create(str(data.get("name", "")), _bool(data.get("keep_history"), True)))
    except ValueError:
        return jsonify({"error": "Give the project a name (letters or numbers)."}), 400


@bp.route("/api/studio/projects/<pid>", methods=["POST", "DELETE"])
def projects_update(pid):
    pr = projects()
    if request.method == "DELETE":
        return jsonify({"ok": pr.delete(pid)}) if pr.get(pid) else abort(404)
    data = request.get_json(force=True, silent=True) or {}
    p = pr.update(pid, data.get("name"), _bool(data.get("keep_history")))
    return jsonify(p) if p else abort(404)


@bp.route("/api/studio/projects/<pid>/chats", methods=["GET", "POST", "DELETE"])
def project_chats(pid):
    pr = projects()
    if not pr.get(pid):
        abort(404)
    if request.method == "DELETE":  # forget every chat in the project
        return jsonify({"ok": True, "deleted": pr.clear_history(pid)})
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        return jsonify(pr.new_chat(pid, saved=_bool(data.get("saved"))))
    return jsonify(pr.chats(pid))


@bp.route("/api/studio/projects/<pid>/dashboard")
def project_dashboard(pid):
    """The free first step of "Build dashboard": inventory, relatedness and price check.
    Reads only what Studio already extracted; calls no model and changes nothing."""
    from m2lab import dashboard

    pr = projects()
    if not pr.get(pid):
        abort(404)
    return jsonify(dashboard.check(S(), ledger(), pr, pid, pol.load_policy(), pol.audit_path()))


@bp.route("/api/studio/chats/<cid>", methods=["GET", "POST", "DELETE"])
def chat_item(cid):
    pr = projects()
    if request.method == "DELETE":
        return jsonify({"ok": pr.delete_chat(cid)})
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        ch = pr.update_chat(cid, data.get("title"), _bool(data.get("saved")))
    else:
        ch = pr.chat(cid)
    return jsonify(ch) if ch else abort(404)


def _slim_file(f: dict) -> dict:
    keep = {k: f.get(k) for k in ("file_id", "name", "rel_path", "kind", "size", "page_count", "doc_type",
                                  "doc_type_confidence", "doc_type_rationale", "classified_by", "skill", "previews",
                                  "warnings", "metadata", "entities", "signals")}
    keep["title_block"] = {k: {"value": v["value"], "evidence": v.get("evidence"), "loc": v.get("loc"), "by": v.get("by", "rules"),
                               **({"box": v["box"]} if v.get("box") else {})}
                           for k, v in f.get("title_block", {}).items()}
    for sec in ("dimensions", "bom", "revisions", "notes", "key_facts"):
        keep[sec] = f.get(sec, [])[:500]
    keep["tables"] = [{**t, "rows": t.get("rows", [])[:50]} for t in f.get("tables", [])]
    keep["evidence"] = {e["id"]: e.get("loc", "") for e in f.get("evidence", [])}
    # where each value sits on its page (fractions of the page), for the boxes in the review studio
    keep["boxes"] = {e["id"]: e["box"] for e in f.get("evidence", []) if e.get("box")}
    # readable places for citation chips ("Page 3 · Box 1") and the page each one is on
    keep["labels"] = {e["id"]: e["label"] for e in f.get("evidence", []) if e.get("label")}
    keep["pages"] = {e["id"]: e["page"] for e in f.get("evidence", []) if e.get("page")}
    # the readable text of the file, line by line, so the viewer can highlight what a field came from
    keep["evidence_lines"] = [{"id": e["id"], "kind": e.get("kind"), "loc": e.get("loc", ""), "label": e.get("label", ""),
                               "text": str(e.get("user_text") or e.get("text", ""))[:1200],
                               **({"read_text": str(e.get("text", ""))[:1200], "corrected": True} if e.get("user_text") else {})}
                              for e in f.get("evidence", [])[:600]]
    keep["viewable"] = f.get("kind") in VIEW_KIND or Path(f.get("name", "")).suffix.lower() in INLINE_TYPES
    return keep


def _job_files(d: Path) -> tuple[list[dict], dict | None]:
    """Full file records: final results, or what was read so far while waiting for review."""
    for name in ("result.json", "pending.json"):
        if (d / name).exists():
            try:
                data = json.loads((d / name).read_text())
                # a passage you retyped is read as you wrote it, by Ask and everything else
                for f in data.get("files", []):
                    f["evidence"] = [{**e, "text": e["user_text"]} if e.get("user_text") else e for e in f.get("evidence", [])]
                return data.get("files", []), data
            except (OSError, ValueError):
                continue
    return [], None


@bp.route("/api/studio/jobs/<job_id>")
def job(job_id):
    lg = ledger()
    row = lg.get_job(job_id)
    if not row:
        abort(404)
    d = _job_dir(job_id)
    result = None
    if (d / "result.json").exists():
        try:  # the pipeline may be rewriting it right now
            r = json.loads((d / "result.json").read_text())
            r["files"] = [_slim_file(f) for f in r.get("files", [])]
            result = r
        except (OSError, ValueError):
            result = None
    if result is None and row["status"] == "needs_review":
        files, _ = _job_files(d)
        result = {"files": [_slim_file(f) for f in files],
                  "findings": (row.get("review") or {}).get("findings", []), "pending": True}
    return jsonify({"job": row, "result": result, "events": lg.events(job_id)})


@bp.route("/api/studio/jobs/<job_id>/events")
def job_events(job_id):
    return jsonify(ledger().events(job_id, after_id=max(0, request.args.get("after", 0, type=int))))


@bp.route("/api/studio/jobs/<job_id>/files/<path:name>")
def job_file(job_id, name):
    d = _job_dir(job_id)
    forecast = bool(FORECAST_FILE.match(name))
    if name not in RESULT_FILES and not PREVIEW.match(name) and not forecast:
        abort(404)
    target = (d / name).resolve()
    if not target.is_relative_to(d) or not target.exists():
        abort(404)
    as_attachment = request.args.get("download") == "1"
    resp = send_from_directory(d, name, as_attachment=as_attachment)
    if forecast:
        resp.headers["Content-Security-Policy"] = FORECAST_CSP
    return resp


def _moved_source(job_id: str, old: Path, inbox: Path, n_files: int) -> Path | None:
    """Where a job's file is now, when it was moved into or out of a project after the job ran.

    The results keep the path the file had then; the ledger has where its drop is now."""
    src = (ledger().get_job(job_id) or {}).get("source")
    if not src:
        return None
    entry = Path(src)
    if entry.is_file():
        return entry if n_files == 1 else None
    if not entry.is_dir():
        return None
    try:
        parts = old.relative_to(inbox).parts
    except ValueError:
        return None
    # the drop was a folder straight in the inbox (inbox/drop/...) or in a project (inbox/project/drop/...)
    for skip in (1, 2):
        if len(parts) > skip:
            cand = entry.joinpath(*parts[skip:])
            if cand.is_file():
                return cand
    return None


def _source_path(job_id: str, file_id: str) -> Path:
    """The job's original file: only files of this job, only from inside the inbox, never through a symlink."""
    if not re.fullmatch(r"F\d{1,4}", file_id):
        abort(404)
    files, _ = _job_files(_job_dir(job_id))
    rec_ = next((f for f in files if f.get("file_id") == file_id), None)
    if not rec_ or not rec_.get("path"):
        abort(404)
    raw = Path(rec_["path"])
    inbox = S().inbox.resolve()
    if not raw.exists() and not raw.is_symlink():
        raw = _moved_source(job_id, raw, inbox, len(files)) or raw
    try:
        real = raw.resolve(strict=True)
    except (OSError, RuntimeError):
        abort(404)
    if raw.is_symlink() or not real.is_relative_to(inbox) or not real.is_file():
        abort(404)
    return real


THUMB_SIDE = 360


@bp.route("/api/studio/jobs/<job_id>/thumb/<file_id>/<int:page>")
def job_thumb(job_id, file_id, page):
    """A small picture of one page (PDF) or of the image itself, for the graph. Kept with the job's results."""
    import io

    from PIL import Image

    if not 1 <= page <= 5000:
        abort(404)
    d = _job_dir(job_id)
    cache = d / "thumbs" / f"{file_id}-p{page}.jpg"
    if not cache.exists():
        real = _source_path(job_id, file_id)
        ext = real.suffix.lower()
        try:
            if ext == ".pdf":
                from m2lab.eyes import render_page

                data = render_page(real, page, max_side=THUMB_SIDE)
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"} and page == 1:
                im = Image.open(real)
                im.thumbnail((THUMB_SIDE, THUMB_SIDE))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=82)
                data = buf.getvalue()
            else:
                abort(404)
        except Exception:
            abort(404)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    resp = make_response(cache.read_bytes())
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


def _with_thumbs(nodes: list[dict], edges: list[dict]) -> None:
    """Give figures, tables and drawings a picture of their page (shown in the graph's dots)."""
    want = {n["id"]: n for n in nodes if n["type"] in {"figure", "table", "formula", "drawing", "document"}}
    files_of: dict[str, dict] = {}

    def file_id(job: str, name: str) -> str | None:
        if job not in files_of:
            try:
                files_of[job] = {f.get("name"): f.get("file_id") for f in _job_files(_job_dir(job))[0]}
            except Exception:
                files_of[job] = {}
        return files_of[job].get(name)

    for e in edges:
        n = want.get(e["dst"]) or (want.get(e["src"]) if want.get(e["src"], {}).get("type") in {"drawing", "document"} else None)
        if not n or n.get("thumb") or not e.get("job_id") or not JOB_ID.match(e["job_id"]):
            continue
        try:
            props = json.loads(e.get("props") or "{}") if isinstance(e.get("props"), str) else (e.get("props") or {})
        except ValueError:
            props = {}
        fid = str(props.get("evidence") or "").split(":")[0] or file_id(e["job_id"], e.get("file", ""))
        page = props.get("page") or 1
        if n["type"] in {"drawing", "document"}:
            page = 1
        if fid and re.fullmatch(r"F\d{1,4}", fid) and isinstance(page, int):
            n["thumb"] = f"/api/studio/jobs/{e['job_id']}/thumb/{fid}/{page}"


@bp.route("/api/studio/jobs/<job_id>/source/<file_id>")
def job_source(job_id, file_id):
    """The original file, so a reviewer can look at it before approving.

    Only files of this job, only from inside the inbox, never through a symlink.
    PDFs and images are shown inline; everything else is a download (or plain
    text with ?as=text), so nothing a dropped file contains can run in the page.
    """
    real = _source_path(job_id, file_id)
    ext = real.suffix.lower()
    want_text = request.args.get("as") == "text"
    if want_text:
        if real.stat().st_size > 2 * 1024 * 1024:
            abort(413)
        resp = make_response(real.read_bytes().decode("utf-8", "replace"))
        resp.headers["Content-Type"] = "text/plain; charset=utf-8"
        resp.headers["Content-Disposition"] = "inline"
    elif ext in INLINE_TYPES and request.args.get("download") != "1":
        resp = make_response(send_from_directory(real.parent, real.name, mimetype=INLINE_TYPES[ext]))
        resp.headers["Content-Disposition"] = "inline"
    else:
        resp = make_response(send_from_directory(real.parent, real.name, as_attachment=True,
                                                 mimetype="application/octet-stream"))
    # the file can be framed by the Studio page itself, and nothing in it may run scripts
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    if ext == ".pdf" and not want_text:
        # browsers refuse to render a PDF in a sandboxed document; their PDF viewers do not run page scripts
        resp.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    else:
        resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'"
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


def _frac(v) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, x)) if x == x else 0.0  # NaN becomes 0


def _review_marks(data: dict) -> tuple[list[dict], list[dict]]:
    """The reviewer's verdict on each issue and the notes they put on the pages, cleaned and bounded."""
    verdicts = []
    for v in (data.get("verdicts") or [])[:200]:
        if isinstance(v, dict) and v.get("verdict") in {"agree", "dismiss"}:
            verdicts.append({"finding_id": str(v.get("finding_id", ""))[:60], "verdict": v["verdict"],
                             "reason": str(v.get("reason", ""))[:300]})
    markups = []
    for m in (data.get("markups") or [])[:200]:
        if not isinstance(m, dict) or m.get("kind") not in {"pin", "box"}:
            continue
        try:
            page = max(1, min(9999, int(m.get("page", 1))))
        except (TypeError, ValueError):
            page = 1
        mk = {"kind": m["kind"], "file_id": str(m.get("file_id", ""))[:10], "page": page,
              "x": _frac(m.get("x")), "y": _frac(m.get("y")), "text": str(m.get("text", ""))[:300],
              "finding_id": str(m.get("finding_id", ""))[:60]}
        if m["kind"] == "box":
            mk["w"], mk["h"] = _frac(m.get("w")), _frac(m.get("h"))
        markups.append(mk)
    return verdicts, markups


@bp.route("/api/studio/jobs/<job_id>/stop", methods=["POST"])
def stop_job(job_id):
    """Stop a queued or running job. Nothing it made so far is published."""
    new = ledger().request_stop(job_id)
    if not new:
        row = ledger().get_job(job_id) or {}
        if row.get("status") == "publishing":
            return jsonify({"error": "The results are being saved now and will be ready in a moment, so it can't be stopped."}), 409
        return jsonify({"error": "This file is not being processed, so there is nothing to stop."}), 409
    return jsonify({"ok": True, "status": new})


@bp.route("/api/studio/jobs/<job_id>/decision", methods=["POST"])
def decision(job_id):
    lg = ledger()
    row = lg.get_job(job_id)
    if not row or row["status"] != "needs_review":
        return jsonify({"error": "This job is not waiting for a review."}), 409
    data = request.get_json(force=True, silent=True) or {}
    action = data.get("action")
    if action not in {"approve", "reject"}:
        return jsonify({"error": "action must be approve or reject"}), 400
    edits = []
    for e in (data.get("edits") or [])[:50]:
        if not isinstance(e, dict):
            continue
        tb = {str(k)[:40]: str(v)[:200] for k, v in (e.get("title_block") or {}).items() if isinstance(v, (str, int, float))}
        edits.append({"file_id": str(e.get("file_id", ""))[:10], "title_block": tb, "doc_type": e.get("doc_type")})
    plans = {}
    raw_plans = data.get("forecast_plans") if isinstance(data.get("forecast_plans"), dict) else {}
    for fid, e in list(raw_plans.items())[:20]:
        if not isinstance(e, dict) or not re.fullmatch(r"F\d{1,4}", str(fid)):
            continue
        edit = {}
        if isinstance(e.get("target"), str):
            edit["target"] = e["target"][:60]
        if isinstance(e.get("horizon"), (int, float, str)) and str(e["horizon"]).strip().isdigit():
            edit["horizon"] = int(str(e["horizon"]).strip())
        for k in ("hierarchy", "drivers"):
            if isinstance(e.get(k), list):
                edit[k] = [str(x)[:60] for x in e[k][:6]]
        if isinstance(e.get("scenarios"), list):
            edit["scenarios"] = [{"name": str(sc.get("name", "Scenario"))[:60],
                                  "changes": [str(c)[:80] for c in (sc.get("changes") or [])[:8]]}
                                 for sc in e["scenarios"][:6] if isinstance(sc, dict)]
        plans[str(fid)] = edit  # the pipeline validates every value against the file's columns
    verdicts, markups = _review_marks(data)
    lg.put_decision(job_id, {"action": action, "note": str(data.get("note", ""))[:500], "edits": edits,
                             "forecast_plans": plans, "verdicts": verdicts, "markups": markups})
    lg.event(job_id, "review", "Your decision was sent to the agent", {"action": action})
    return jsonify({"ok": True})


SEVERITIES = ("critical", "major", "minor", "info")
EDITABLE = {"title": 200, "detail": 2000, "recommendation": 1000}
_FINDINGS_LOCK = threading.Lock()


def _change_finding(job_id: str, finding_id: str, change) -> dict:
    """Apply ``change(finding)`` to one issue of a finished file and save result.json atomically.

    result.json is what the file page and Ask read; the report files are not rewritten."""
    d = _job_dir(job_id)
    path = d / "result.json"
    if not ledger().get_job(job_id) or not path.exists():
        abort(make_response(jsonify({"error": "This file has no finished results yet. Review it first."}), 409))
    with _FINDINGS_LOCK:
        result = json.loads(path.read_text())
        finding = next((x for x in result.get("findings") or [] if isinstance(x, dict) and x.get("id") == finding_id), None)
        if finding is None:
            abort(404)
        change(finding)
        _save_result(d, result)
    _learn(job_id, finding, result.get("files") or [])
    return finding


def _save_result(d: Path, result: dict) -> None:
    """Write result.json atomically, then bring report.md and the Excel file up to date with it."""
    path = d / "result.json"
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    os.replace(tmp, path)
    from m2lab import outputs

    for name, write in (("report.md", outputs.write_report), ("extraction.xlsx", outputs.write_excel)):
        if not (d / name).exists():
            continue
        tmp = d / f".{secrets.token_hex(4)}.{name}"
        try:
            write(result, tmp)
            os.replace(tmp, d / name)
        except Exception:  # the saved change matters more than the refreshed file
            log.exception("could not refresh %s in %s", name, d.name)
            tmp.unlink(missing_ok=True)


@bp.route("/api/studio/jobs/<job_id>/evidence/<ev_id>/text", methods=["POST"])
def evidence_text(job_id, ev_id):
    """Retype a passage Studio read wrongly. What it read stays as it was; yours goes into
    the report, the Excel file, the Text view and answers about this file. Empty text clears it."""
    if not re.fullmatch(r"F\d{1,4}:[A-Za-z]{1,4}\d{1,6}", ev_id):
        abort(404)
    d = _job_dir(job_id)
    path = d / "result.json"
    if not ledger().get_job(job_id) or not path.exists():
        return jsonify({"error": "This file has no finished results yet. Review it first."}), 409
    text = str((request.get_json(force=True, silent=True) or {}).get("text") or "").strip()[:4000]
    with _FINDINGS_LOCK:
        result = json.loads(path.read_text())
        e = next((e for f in result.get("files") or [] for e in f.get("evidence") or [] if e.get("id") == ev_id), None)
        if e is None:
            abort(404)
        if text and text != str(e.get("text") or "").strip():
            e["user_text"] = text
        else:
            e.pop("user_text", None)
        _save_result(d, result)
    ledger().event(job_id, "review", "You corrected the text of a passage" if e.get("user_text") else "You went back to the text Studio read",
                   {"evidence": ev_id, "where": e.get("label") or e.get("loc", "")})
    return jsonify({"ok": True, "user_text": e.get("user_text")})


def _job_rel(job_id: str, f: dict) -> str:
    """Where a job's file is in the inbox now, for folder rules. ``rel_path`` alone can be just the file's name."""
    row, rel = ledger().get_job(job_id), str(f.get("rel_path") or "")
    try:
        src = _inbox_rel(Path(row["source"]), S().inbox) if row and row.get("source") else ""
    except ValueError:
        return rel
    return rel if not src or rel.startswith(f"{src}/") else src


def _look_plan(job_id: str, finding_id: str) -> dict:
    """What "Look at the page again" would do for one issue: which page, which model, about what cost."""
    from m2lab import eyes as ey

    d = _job_dir(job_id)
    path = d / "result.json"
    if not ledger().get_job(job_id) or not path.exists():
        abort(make_response(jsonify({"error": "This file has no finished results yet. Review it first."}), 409))
    result = json.loads(path.read_text())
    finding = next((x for x in result.get("findings") or [] if isinstance(x, dict) and x.get("id") == finding_id), None)
    if finding is None:
        abort(404)
    cited = [e for e in finding.get("evidence") or [] if isinstance(e, str)]
    evs = {e["id"]: (f, e) for f in result.get("files") or [] for e in f.get("evidence") or []
           if isinstance(e, dict) and e.get("id") in cited}
    pages = [(f, e.get("page")) for f, e in evs.values() if isinstance(e.get("page"), int)]
    plan = {"finding": finding, "result": result, "dir": d, "can": False, "reason": "", "page": None, "file": None,
            "passages": {}, "model": "", "est_usd": None}
    if not pages:
        plan["reason"] = "This issue does not point at a page, so there is no page to look at."
        return plan
    f, page = pages[0]
    plan.update(file=f, page=page, passages={k: str(e.get("user_text") or e.get("text") or "")
                                             for k, (ff, e) in evs.items() if ff is f and e.get("page") == page})
    src = Path(f.get("path") or "")
    if not (src.is_file() and src.suffix.lower() == ".pdf"):
        row = ledger().get_job(job_id)
        src = Path(row["source"]) if row else Path()
        if src.is_dir():
            src = src / (f.get("rel_path") or "")
    rel = plan["rel"] = _job_rel(job_id, f)
    s = cx.pick(S(), "review", rel)
    if not (src.is_file() and src.suffix.lower() == ".pdf" and src.resolve().is_relative_to(s.inbox.resolve())):
        plan["reason"] = "Looking again works for PDF files that are still in the inbox."
        return plan
    plan["src"] = src
    e = ey.eyes_settings(s)
    if e is None:
        plan["reason"] = ("No model that sees images is set up. In Settings, choose an eyes model, "
                          "for example one marked Sees images." if s.agent_enabled and s.vision
                          else "Turn on page pictures and connect a model in Settings first.")
        return plan
    plan.update(can=True, eyes=e, model=e.model, est_usd=ey.estimate_usd(s, e.model))
    return plan


@bp.route("/api/studio/jobs/<job_id>/findings/<finding_id>/look", methods=["GET", "POST"])
def finding_look(job_id, finding_id):
    """Look at the page again: send only the page this issue cites, as a picture, to the eyes model.

    GET says what it would send and about what it costs. POST does it and keeps the answer on the issue
    as a suggestion; nothing changes in the results until the person uses it."""
    plan = _look_plan(job_id, finding_id)
    info = {"can": plan["can"], "reason": plan["reason"], "page": plan["page"], "model": plan["model"],
            "est_usd": plan["est_usd"], "passages": len(plan["passages"]),
            "file": (plan["file"] or {}).get("name", "")}
    if request.method == "GET" or not plan["can"]:
        return jsonify(info), (200 if request.method == "GET" or plan["can"] else 409)
    from m2lab import eyes as ey

    ledger().event(job_id, "eyes", f"Eyes ({plan['model']}) is looking at page {plan['page']} again", {"finding": finding_id})
    try:
        jpeg = ey.render_page(plan["src"], plan["page"])
        look = ey.look_again(plan["eyes"], cx.policy_for(plan["eyes"], pol.load_policy()), jpeg, plan["finding"],
                             plan["passages"], job_id=job_id, rel_path=plan["rel"])
    except pol.PolicyViolation as exc:
        return jsonify({"error": f"Blocked by your policy: {exc}"}), 403
    except Exception as exc:
        log.warning("look again failed: %s", exc)
        return jsonify({"error": f"The eyes model could not look at the page: {pol.scrub(str(exc))[:200]}"}), 502
    look.update(model=plan["model"], page=plan["page"],
                at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                read={k: v for k, v in plan["passages"].items() if k in look["readings"]})

    with _FINDINGS_LOCK:
        d = plan["dir"]
        result = json.loads((d / "result.json").read_text())
        x = next((x for x in result.get("findings") or [] if isinstance(x, dict) and x.get("id") == finding_id), None)
        if x is None:
            abort(404)
        x["look"] = look
        _save_result(d, result)
    ledger().event(job_id, "eyes", f"Eyes looked at page {plan['page']}: "
                   + {"yes": "the issue holds", "no": "the issue does not hold", "unsure": "not sure"}[look["holds"]],
                   {"finding": finding_id, "readings": len(look["readings"])})
    return jsonify({**info, "look": look})


@bp.route("/api/studio/jobs/<job_id>/findings/<finding_id>/recheck", methods=["GET", "POST"])
def finding_recheck(job_id, finding_id):
    """Ask the Reviewer to re-check one issue with the text as it is now, after a correction.

    Only this issue and the passages it cites are sent, as text. GET says to which model and about
    what cost; POST does it and keeps the answer on the issue. Nothing else changes until the person
    acts on it (Dismiss it, or Use the Reviewer's update)."""
    from m2lab import recheck as rc

    d = _job_dir(job_id)
    path = d / "result.json"
    if not ledger().get_job(job_id) or not path.exists():
        return jsonify({"error": "This file has no finished results yet. Review it first."}), 409
    result = json.loads(path.read_text())
    finding = next((x for x in result.get("findings") or [] if isinstance(x, dict) and x.get("id") == finding_id), None)
    if finding is None:
        abort(404)
    passages = rc.passages_now(finding, [f for f in result.get("files") or [] if isinstance(f, dict)])
    rel = _job_rel(job_id, next((f for f in result.get("files") or [] if isinstance(f, dict)), {}))
    s = cx.pick(S(), "review", rel)
    info = {"can": s.agent_enabled and bool(passages), "model": s.model if s.agent_enabled else "",
            "est_usd": rc.estimate_usd(s) if s.agent_enabled else None, "passages": len(passages),
            "corrected": sum(v["corrected"] for v in passages.values()),
            "reason": "" if passages else "This issue cites no text, so there is nothing to re-check."}
    if not s.agent_enabled:
        info["reason"] = "Connect a model in Settings first."
    if request.method == "GET" or not info["can"]:
        return jsonify(info), (200 if request.method == "GET" else 409)
    ledger().event(job_id, "review", f"Reviewer is re-checking one issue: {str(finding.get('title', ''))[:80]}", {"finding": finding_id})
    try:
        out = rc.recheck(s, cx.policy_for(s, pol.load_policy()), finding, passages, job_id=job_id, rel_path=rel)
    except pol.PolicyViolation as exc:
        return jsonify({"error": f"Blocked by your policy: {exc}"}), 403
    except Exception as exc:
        log.warning("re-check failed: %s", exc)
        return jsonify({"error": f"The Reviewer could not re-check this issue: {pol.scrub(str(exc))[:200]}"}), 502
    out.update(model=s.model, at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               basis={k: v["now"] for k, v in passages.items()})
    with _FINDINGS_LOCK:
        result = json.loads(path.read_text())
        x = next((x for x in result.get("findings") or [] if isinstance(x, dict) and x.get("id") == finding_id), None)
        if x is None:
            abort(404)
        x["recheck"] = out
        _save_result(d, result)
    words = {"resolved": "the issue is resolved", "still_holds": "the issue still holds", "changed": "the issue has changed"}
    ledger().event(job_id, "review", f"Reviewer re-checked one issue: {words[out['status']]}", {"finding": finding_id})
    return jsonify({**info, "recheck": out})


def _learn(job_id: str, finding: dict, files: list) -> None:
    """Keep the lesson this verdict or edit teaches, on this computer only (Settings > Lessons)."""
    s = S()
    if not s.learn:
        return
    try:
        from m2lab import lessons

        lessons.observe(s.state_dir, job_id, finding, [f for f in files if isinstance(f, dict)])
    except Exception as exc:  # a lesson is a nice-to-have: the verdict or edit is already saved
        log.warning("Could not save a lesson: %s", exc)


@bp.route("/api/studio/jobs/<job_id>/findings/<finding_id>/verdict", methods=["POST"])
def finding_verdict(job_id, finding_id):
    """Agree with or dismiss one issue of a finished file, after the review is over. An empty verdict clears it."""
    data = request.get_json(force=True, silent=True) or {}
    verdict = str(data.get("verdict") or "")
    if verdict not in {"", "agree", "dismiss"}:
        return jsonify({"error": "The verdict must be agree or dismiss."}), 400

    def change(finding):
        if verdict:
            finding["review"] = {"finding_id": finding_id, "verdict": verdict,
                                 "reason": str(data.get("reason") or "")[:300] if verdict == "dismiss" else ""}
        else:
            finding.pop("review", None)

    finding = _change_finding(job_id, finding_id, change)
    ledger().event(job_id, "review", {"agree": "You agreed with an issue", "dismiss": "You dismissed an issue",
                                      "": "You cleared your verdict on an issue"}[verdict],
                   {"finding_id": finding_id, "title": str(finding.get("title", ""))[:120], "verdict": verdict})
    return jsonify({"ok": True, "review": finding.get("review")})


@bp.route("/api/studio/jobs/<job_id>/findings/<finding_id>/edit", methods=["POST"])
def finding_edit(job_id, finding_id):
    """Your own wording of an issue: title, severity, what is wrong, suggested fix.

    Kept as ``user_edit`` next to the agent's fields, which stay as they were, so both can be shown
    (and, later, learned from). Fields equal to the agent's are left out; nothing left clears the edit."""
    data = request.get_json(force=True, silent=True) or {}
    if "severity" in data and data["severity"] not in SEVERITIES:
        return jsonify({"error": "Severity must be critical, major, minor or info."}), 400
    if "title" in data and not str(data["title"] or "").strip():
        return jsonify({"error": "The issue needs a title."}), 400

    def change(finding):
        edit = {}
        for k in ("severity", *EDITABLE):
            if k not in data:
                continue
            v = str(data[k] or "").strip()[:EDITABLE.get(k, 20)]
            if v != str(finding.get(k) or "").strip():
                edit[k] = v
        if edit:
            finding["user_edit"] = edit
        else:
            finding.pop("user_edit", None)

    finding = _change_finding(job_id, finding_id, change)
    ledger().event(job_id, "review", "You edited an issue" if finding.get("user_edit") else "You went back to the agent's wording of an issue",
                   {"finding_id": finding_id, "title": str(finding.get("title", ""))[:120],
                    "changed": sorted((finding.get("user_edit") or {}).keys())})
    return jsonify({"ok": True, "user_edit": finding.get("user_edit")})


@bp.route("/api/studio/lessons")
def lessons_list():
    from m2lab import lessons

    s = S()
    return jsonify({"enabled": s.learn, "lessons": lessons.public(lessons.load(s.state_dir)),
                    "max": lessons.MAX_LESSONS})


@bp.route("/api/studio/lessons", methods=["POST"])
def lessons_switch():
    """Turn "Learn from my edits" on or off. Off stops new lessons and the agent stops reading them;
    ``delete: true`` also deletes the saved ones."""
    from m2lab import lessons

    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return jsonify({"error": "enabled must be true or false"}), 400
    s = S()
    save_setup(s.outbox, {"learn": data["enabled"]})
    if _inbox_ref is not None:
        _inbox_ref.reload_settings()
    deleted = lessons.clear(s.state_dir) if data.get("delete") is True else 0
    return jsonify({"ok": True, "enabled": data["enabled"], "deleted": deleted})


@bp.route("/api/studio/lessons", methods=["DELETE"])
def lessons_clear():
    from m2lab import lessons

    return jsonify({"ok": True, "deleted": lessons.clear(S().state_dir)})


@bp.route("/api/studio/lessons/<lesson_id>", methods=["DELETE"])
def lessons_delete(lesson_id):
    from m2lab import lessons

    if not re.fullmatch(r"[0-9a-f]{12}", lesson_id) or not lessons.delete(S().state_dir, lesson_id):
        abort(404)
    return jsonify({"ok": True})


@bp.route("/api/studio/jobs/<job_id>/ask", methods=["POST"])
def job_ask(job_id):
    """Questions about one job's own files; answers cite evidence ids the page turns into page links."""
    if not ledger().get_job(job_id):
        abort(404)
    data = request.get_json(force=True, silent=True) or {}
    q = str(data.get("question", "")).strip()
    if not q:
        return jsonify({"error": "Type a question."}), 400
    files, full = _job_files(_job_dir(job_id))
    fid = str(data.get("file_id") or "")
    if re.fullmatch(r"F\d{1,4}", fid):
        files = [f for f in files if f.get("file_id") == fid] or files
    history = [{"role": "user" if h.get("role") == "user" else "assistant", "content": str(h.get("content", ""))[:4000], "via": str(h.get("via") or "")}
               for h in (data.get("history") or []) if isinstance(h, dict)][-6:]
    try:
        from m2lab.doc_ask import answer_document
    except ImportError as exc:
        return jsonify({"error": f"The agent runtime is not installed: {exc}"}), 500
    r = answer_document(q, cx.pick(S(), "ask", _job_rel(job_id, files[0]) if files else None), files, history, findings=(full or {}).get("findings"))
    pr = projects()
    ch = pr.chat(str(data.get("chat_id") or ""))
    if ch and ch["saved"]:  # keep it with the chat it was asked in, marked with the file it was about
        pr.add(ch["id"], "user", q, {"job_id": job_id})
        pr.add(ch["id"], "bot", r.get("answer", ""), {"sources": r.get("sources"), "mode": r.get("mode"), "note": r.get("note"), "via": r.get("via"),
                                                       "job_id": job_id})
    return jsonify(r)


@bp.route("/api/studio/jobs/<job_id>/rerun", methods=["POST"])
def rerun(job_id):
    row = ledger().get_job(job_id)
    if not row:
        abort(404)
    src = Path(row["source"])
    s = S()
    if not src.exists() or not src.resolve().is_relative_to(s.inbox.resolve()):
        return jsonify({"error": "The original file is no longer in the inbox."}), 409
    if _inbox_ref is None:
        return jsonify({"error": "The inbox worker is not running in this process."}), 409
    data = request.get_json(force=True, silent=True) or {}
    recipe = rec.RecipeBook(s.state_dir).get(data.get("recipe_id", "")) if data.get("recipe_id") else None
    # per-call override: flipping the shared flag would race the watcher thread's own submits
    new_id = _inbox_ref.submit(src, recipe=recipe, reprocess=True)
    return jsonify({"ok": True, "job_id": new_id})


@bp.route("/api/studio/jobs/<job_id>/move", methods=["POST"])
def move_job(job_id):
    """Move a job's file into another project (or out of every project, back to the inbox).

    The file itself is moved, never deleted; its results, review and chats stay as they are."""
    row = ledger().get_job(job_id)
    if not row:
        abort(404)
    if row["status"] in BUSY:
        return jsonify({"error": "This file is still being worked on. Wait until it is done, or stop it first."}), 409
    pid = str((request.get_json(force=True, silent=True) or {}).get("project") or "all")
    pr = projects()
    if not pr.get(pid):
        return jsonify({"error": "That project no longer exists."}), 404
    old = Path(row["source"])
    try:
        new = pr.move_entry(old, pid)
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 409
    except (ValueError, OSError) as e:
        log.warning("move %s failed: %s", job_id, type(e).__name__)
        return jsonify({"error": str(e) if isinstance(e, ValueError) else "The file could not be moved."}), 400
    if new != Path(os.path.realpath(old)):
        from m2lab.watcher import fingerprint, safe_entries

        new = S().inbox / new.relative_to(os.path.realpath(S().inbox))  # the inbox as the watcher spells it

        try:
            sources, _ = safe_entries(S(), new)
            fp = fingerprint(sources) if sources else None
        except OSError:
            fp = None
        ledger().relocate(row["source"], str(new), row.get("fingerprint"), fp)
    return jsonify({"ok": True, "project": pr.project_for_path(new), "name": new.name})


def _move_into(tmp: Path, dest: Path) -> None:
    """Move a finished staged file into the inbox, even across filesystems.

    Staging lives in the outbox and the inbox may be another mount (two Docker
    volumes), where os.replace fails with EXDEV. Then the file is copied under a
    hidden name the watcher ignores and renamed in place, so the watcher still
    only ever sees complete files.
    """
    try:
        os.replace(tmp, dest)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        part = dest.with_name(f".{dest.name}.part")
        try:
            shutil.copyfile(tmp, part)
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)


def _inbox_rel(p: Path, inbox: Path) -> str:
    """``p`` relative to the inbox, also when one of them is spelled through a symlink (project folders are real paths)."""
    try:
        return str(p.relative_to(inbox))
    except ValueError:
        return str(Path(os.path.realpath(p)).relative_to(os.path.realpath(inbox)))


# ── upload (also from a phone camera) and samples ──────────────────────────
@bp.route("/api/studio/upload", methods=["POST"])
def upload():
    s = S()
    limit = s.max_file_mb * 1024 * 1024
    if request.content_length and request.content_length > limit * 5:
        return jsonify({"error": f"Upload too large (max {s.max_file_mb} MB per file)."}), 413
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files received."}), 400
    folder = secure_filename(request.form.get("folder", ""))[:60]
    base = s.inbox
    p = projects().get(request.form.get("project", "")) if request.form.get("project") else None
    if p and not p["builtin"]:
        base = projects().folder_path(p["folder"])
    target = base / folder if folder and len(files) > 1 else base
    staging = s.state_dir / "uploads"
    staging.mkdir(parents=True, exist_ok=True)
    saved, rejected = [], []
    staged = []
    for f in files[: s.max_files_per_job]:
        name = secure_filename(f.filename or "")
        if not name or Path(name).suffix.lower() not in ALLOWED_EXTENSIONS:
            rejected.append(f"{f.filename}: this file type is not supported yet")
            continue
        tmp = staging / f"{secrets.token_hex(6)}-{name}"
        f.save(tmp)
        if tmp.stat().st_size > limit:
            tmp.unlink()
            rejected.append(f"{name}: larger than {s.max_file_mb} MB")
            continue
        staged.append((tmp, name))
    # move into the inbox only once everything is written (the watcher sees complete files)
    if staged:
        target.mkdir(parents=True, exist_ok=True)
        for tmp, name in staged:
            dest = target / name
            i = 1
            while dest.exists():
                dest = target / f"{Path(name).stem}-{i}{Path(name).suffix}"
                i += 1
            try:
                _move_into(tmp, dest)
            except OSError as e:  # say which file and why, instead of a bare 500
                log.exception("Could not put %s in the inbox", name)
                tmp.unlink(missing_ok=True)
                rejected.append(f"{name}: could not be saved in the inbox folder ({e.strerror or type(e).__name__})")
                continue
            saved.append(_inbox_rel(dest, s.inbox))
    if rejected and not saved:
        return jsonify({"error": "Nothing was added. " + " · ".join(rejected), "saved": [], "rejected": rejected}), 422
    return jsonify({"saved": saved, "rejected": rejected})


# ── phone scanner: clean a page photo, then file receipts / pages into the inbox ─────────
MAX_SCAN_PAGES = 30


HEIC = (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypheim", b"ftypheis", b"ftypmif1", b"ftypmsf1")


def _photo_bytes(f, limit: int) -> bytes:
    data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{f.filename or 'photo'} is larger than {limit // (1024 * 1024)} MB")
    if data[4:12] in HEIC:
        raise ValueError("it is an iPhone HEIC photo. On the iPhone: Settings → Camera → Formats → Most Compatible")
    return data


@bp.route("/api/studio/scan/clean", methods=["POST"])
def scan_clean():
    """One photo in, the cleaned page out (JPEG). The phone shows it before anything is filed."""
    from m2lab import scan

    s = S()
    f = request.files.get("photo")
    if not f:
        return jsonify({"error": "No photo received."}), 400
    try:
        data = _photo_bytes(f, s.max_file_mb * 1024 * 1024)
        im, info = scan.clean_page(data, crop=request.form.get("crop", "1") != "0")
    except Exception as exc:  # not an image, too big, broken file
        return jsonify({"error": f"Could not read this photo: {str(exc)[:120]}"}), 400
    resp = make_response(scan.to_jpeg(im))
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["X-Scan-Info"] = json.dumps(info.as_dict())
    return resp


@bp.route("/api/studio/scan", methods=["POST"])
def scan_file():
    """File scanned pages: each receipt becomes its own file; book pages and notes become one PDF.

    Pages are re-encoded here (drops EXIF and GPS location). ``cleaned=1`` means the phone already sent
    pages from /scan/clean; otherwise they are cleaned now. ``project`` files the scan into that
    project's folder; only the computer may choose it. A paired phone always files into the inbox,
    so a lost phone cannot steer files anywhere.
    """
    from m2lab import expenses as exp
    from m2lab import scan

    s = S()
    kind = request.form.get("kind", "document")
    if kind not in scan.KINDS:
        return jsonify({"error": "Unknown kind of scan."}), 400
    photos = request.files.getlist("pages")[:MAX_SCAN_PAGES]
    if not photos:
        return jsonify({"error": "No pages received."}), 400
    group_name = re.sub(r"[\x00-\x1f/\\]", " ", request.form.get("trip" if kind == "receipt" else "title", "")).strip()[:80]
    group = exp.slug(group_name) if group_name else ("unfiled" if kind == "receipt" else kind)
    cleaned = request.form.get("cleaned") == "1"
    limit = s.max_file_mb * 1024 * 1024
    pages = []
    try:
        for f in photos:
            data = _photo_bytes(f, limit)
            pages.append(scan.safe_reencode(data) if cleaned else scan.clean_page(data)[0])
    except Exception as exc:
        return jsonify({"error": f"Could not read a page: {str(exc)[:120]}"}), 400
    stamp = time.strftime("%Y%m%d-%H%M%S")
    staging = s.state_dir / "uploads"
    staging.mkdir(parents=True, exist_ok=True)
    out: list[tuple[Path, str]] = []
    if kind == "receipt":
        for i, im in enumerate(pages, start=1):
            name = f"receipt--{group}--{stamp}" + (f"-{i}" if len(pages) > 1 else "") + ".jpg"
            out.append((staging / f"{secrets.token_hex(6)}-{name}", name))
            out[-1][0].write_bytes(scan.to_jpeg(im))
        if group_name:
            exp.Expenses(s.expenses_db).ensure_trip(group, group_name)
    else:
        name = f"{kind}--{group}--{stamp}.pdf"
        out.append((staging / f"{secrets.token_hex(6)}-{name}", name))
        out[0][0].write_bytes(scan.to_pdf(pages))
    where = s.inbox
    pid = request.form.get("project", "")
    if pid and pid != "all" and access_level() != "phone":
        p = projects().get(pid)
        if not p:
            return jsonify({"error": "That project no longer exists."}), 400
        try:
            where = projects().folder_path(p.get("folder") or "")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    saved = []
    for tmp, name in out:  # move in only once written: the watcher sees complete files
        where.mkdir(parents=True, exist_ok=True)
        dest, i = inside(where, name), 2
        while dest.exists() or dest.is_symlink():  # two scans in the same second: never replace the first
            dest = inside(where, f"{Path(name).stem}-{i}{Path(name).suffix}")
            i += 1
        _move_into(tmp, dest)
        saved.append(dest.name)
    return jsonify({"saved": saved, "ocr": scan.ocr_available()})


@bp.route("/api/studio/scan/sample-photos/<int:n>")
def scan_sample_photo(n: int):
    """A sample receipt photo for trying the scanner without a receipt at hand (and for the demo)."""
    from m2lab.samples import SAMPLE_RECEIPTS, make_receipt_photo
    from m2lab.scan import to_jpeg

    if not 0 <= n < len(SAMPLE_RECEIPTS):
        abort(404)
    resp = make_response(to_jpeg(make_receipt_photo(SAMPLE_RECEIPTS[n]["lines"], seed=n), quality=85))
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["Content-Disposition"] = f'inline; filename="{SAMPLE_RECEIPTS[n]["file"]}.jpg"'
    return resp


# ── expense reports ─────────────────────────────────────────────────────────
TRIP = re.compile(r"^[a-z0-9-]{1,60}$")
EXPENSE_FILES = {"expense-report.xlsx", "expenses.csv", "expense-report.md"}


def _expenses():
    from m2lab.expenses import Expenses

    return Expenses(S().expenses_db)


@bp.route("/api/studio/expenses")
def expenses_list():
    return jsonify({"trips": _expenses().trips()})


@bp.route("/api/studio/expenses/<trip>")
def expenses_trip(trip: str):
    if not TRIP.fullmatch(trip):
        abort(404)
    t = _expenses().trip(trip)
    if not t["count"]:
        return jsonify({"error": "No receipts in this trip yet."}), 404
    return jsonify(t)


@bp.route("/api/studio/expenses/<trip>", methods=["POST"])
def expenses_trip_update(trip: str):
    if not TRIP.fullmatch(trip):
        abort(404)
    data = request.get_json(force=True, silent=True) or {}
    ex = _expenses()
    rates = data.get("rates") if isinstance(data.get("rates"), dict) else None
    hc = data.get("home_currency")
    if hc is not None and not re.fullmatch(r"[A-Za-z]{3}|", str(hc)):
        return jsonify({"error": "Use a 3-letter currency code, like EUR or GBP."}), 400
    t = ex.set_trip(trip, name=data.get("name"), home_currency=hc, rates=rates)
    ex.write_reports(trip, S().outbox)
    return jsonify(t)


@bp.route("/api/studio/expenses/items/<int:item_id>", methods=["POST", "DELETE"])
def expenses_item(item_id: int):
    ex = _expenses()
    it = ex.item(item_id)
    if not it:
        abort(404)
    old_trip = it["trip"]  # read before the change: a receipt moved to another trip leaves this one
    if request.method == "DELETE":
        ex.delete_item(item_id)
    else:
        ex.update_item(item_id, request.get_json(force=True, silent=True) or {})
    now = ex.item(item_id)
    out = S().outbox
    for trip in {old_trip, (now or it)["trip"]}:
        # rewrite a trip that is now empty too, or its download would keep listing the receipt
        if ex.trip(trip)["count"] or (out / "expenses" / trip).exists():
            ex.write_reports(trip, out)
    return jsonify({"ok": True, "item": now})


@bp.route("/api/studio/expenses/<trip>/download/<name>")
def expenses_download(trip: str, name: str):
    if not TRIP.fullmatch(trip) or name not in EXPENSE_FILES:
        abort(404)
    folder = S().outbox / "expenses" / trip
    if not (folder / name).exists():
        _expenses().write_reports(trip, S().outbox)
    return send_from_directory(folder, name, as_attachment=True,
                               download_name=f"{trip}-{name}" if not name.startswith(trip) else name)


@bp.route("/api/studio/samples", methods=["POST"])
def samples():
    try:
        from m2lab.samples import generate
    except ImportError:
        return jsonify({"error": "Sample generation needs the 'demo' extra (reportlab)."}), 500
    s = S()
    if (request.get_json(force=True, silent=True) or {}).get("set") == "receipts":
        from m2lab.samples import generate_receipts

        made = generate_receipts(s.inbox)
        return jsonify({"saved": [_inbox_rel(p, s.inbox) for p in made]})
    p = projects().get(str((request.get_json(force=True, silent=True) or {}).get("project") or "all"))
    target = projects().folder_path(p["folder"]) if p and not p["builtin"] else s.inbox
    made = generate(target)  # each sample becomes its own job (the pump folder is one package)
    return jsonify({"saved": [_inbox_rel(p, s.inbox) for p in made]})


# ── ask, graph ──────────────────────────────────────────────────────────────
@bp.route("/api/studio/ask", methods=["POST"])
def ask():
    data = request.get_json(force=True, silent=True) or {}
    q = str(data.get("question", "")).strip()
    if not q:
        return jsonify({"error": "Type a question."}), 400
    try:
        from m2lab.ask import answer
    except ImportError as exc:
        return jsonify({"error": f"The agent runtime is not installed: {exc}"}), 500
    pr = projects()
    p = pr.get(str(data.get("project") or "all")) or pr.get("all")
    ch = pr.chat(str(data.get("chat_id") or ""))
    if ch and ch["project_id"] != p["id"]:
        ch = None
    if ch and ch["saved"]:
        history = pr.history(ch["id"])
    else:  # a temporary chat: the page keeps the last few turns, nothing is stored
        history = [{"role": "user" if h.get("role") == "user" else "assistant", "content": str(h.get("content", ""))[:4000], "via": str(h.get("via") or "")}
                   for h in (data.get("history") or []) if isinstance(h, dict)][-6:]
    s = S()
    s = cx.pick(s, "ask", None if p["builtin"] else f"{p['folder']}/chat")
    if p["builtin"]:
        r = answer(q, s, history)
    else:
        r = answer(q, s, history, scope=pr.file_names(p["id"]), folder=pr.folder_path(p["folder"]),
                   rel_root=f"{p['folder']}/chat")
    if ch and ch["saved"]:
        pr.add(ch["id"], "user", q)
        pr.add(ch["id"], "bot", r.get("answer", ""), {k: r.get(k) for k in ("sources", "suggestions", "note", "mode", "via")})
    return jsonify(r)


@bp.route("/api/studio/graph/deepen", methods=["GET", "POST"])
def graph_deepen():
    """Deepen the graph with the model: GET says which papers, which model and about what cost;
    POST starts it in the background (only when the person pressed the button and saw the cost)."""
    from m2lab import graph_deep as gd

    s = S()
    data = request.get_json(force=True, silent=True) or {} if request.method == "POST" else request.args
    project, job, model = str(data.get("project") or "all"), str(data.get("job") or ""), str(data.get("model") or "")[:120]
    if job and not JOB_ID.match(job):
        abort(404)
    info = gd.plan(s, ledger(), projects(), project, job, model)
    if request.method == "GET":
        return jsonify({**info, "run": gd.RUN})
    if data.get("stop"):
        return jsonify({**info, "run": gd.stop()})
    if gd.RUN.get("running"):
        return jsonify({**info, "run": gd.RUN})
    if not info["can"]:
        return jsonify({**info, "error": info["reason"] or "Every paper here is already deepened."}), 409
    run = gd.start(s, pol.load_policy(), GraphStore(s.graph_db), ledger(), projects(), project, job, info["model"])
    return jsonify({**info, "run": run})


@bp.route("/api/studio/graph")
def graph():
    s = S()
    g = GraphStore(s.graph_db)
    try:  # once per install: fill in documents read before the graph knew their structure
        from m2lab import graph_build

        graph_build.backfill(s, g, ledger(), projects())
    except Exception:
        log.exception("graph backfill failed")
    pid = request.args.get("project", "all")
    jobs = None
    if pid and pid != "all":
        rows = ledger().list_jobs(limit=5000)
        jobs = {r["id"] for r, p in zip(rows, projects().projects_for_paths([r.get("source", "") for r in rows])) if p == pid}
    q = request.args.get("q", "").strip()
    if q:
        res = g.search(q, hops=2)
        if jobs is not None:
            res["edges"] = [e for e in res["edges"] if e.get("job_id") in jobs]
            keep = {e["src"] for e in res["edges"]} | {e["dst"] for e in res["edges"]}
            res["nodes"] = [n for n in res["nodes"] if n["id"] in keep]
        _with_thumbs(res["nodes"], res["edges"])
        return jsonify({"nodes": res["nodes"], "edges": res["edges"], "facts": res["facts"]})
    out = g.export(limit=min(max(request.args.get("limit", 400, type=int), 1), 2000), job_ids=jobs)
    _with_thumbs(out["nodes"], out["edges"])
    return jsonify(out)


@bp.route("/api/studio/graph/node")
def graph_node():
    g = GraphStore(S().graph_db)
    nid = request.args.get("id", "")
    node = g.get_node(nid)
    if not node:
        abort(404)
    labels = {}
    edges = g.edges_of(nid)
    for e in edges:
        for k in (e["src"], e["dst"]):
            if k not in labels:
                n = g.get_node(k)
                labels[k] = n["label"] if n else k
    return jsonify({"node": node, "edges": edges, "labels": labels})


# ── recipes ─────────────────────────────────────────────────────────────────
@bp.route("/api/studio/recipes")
def recipes_list():
    book = rec.RecipeBook(S().state_dir)
    return jsonify({"recipes": [{**r, "steps_view": rec.describe(r)} for r in book.all()],
                    "catalog": rec.STEPS, "agent_tools": rec.AGENT_TOOL_SERVERS})


@bp.route("/api/studio/recipes", methods=["POST"])
def recipes_save():
    data = request.get_json(force=True, silent=True) or {}
    r = rec.RecipeBook(S().state_dir).save(data)
    return jsonify({**r, "steps_view": rec.describe(r)})


@bp.route("/api/studio/recipes/<rid>", methods=["DELETE"])
def recipes_delete(rid):
    return jsonify({"ok": rec.RecipeBook(S().state_dir).delete(rid)})


@bp.route("/api/studio/recipes/draft", methods=["POST"])
def recipes_draft():
    goal = str((request.get_json(force=True, silent=True) or {}).get("goal", "")).strip()
    if not goal:
        return jsonify({"error": "Describe what you want in a sentence."}), 400
    try:
        r = rec.draft_with_model(goal, S(), pol.load_policy())
    except Exception:
        r = rec.draft_offline(goal)
    return jsonify({**r, "steps_view": rec.describe(r)})


# ── policy gateway ──────────────────────────────────────────────────────────
@bp.route("/api/studio/policy")
def policy_get():
    return jsonify({"policy": pol.load_policy(), "path": str(pol.policy_path()), "custom": pol.policy_path().exists()})


@bp.route("/api/studio/policy", methods=["POST"])
def policy_save():
    data = request.get_json(force=True, silent=True) or {}
    merged = pol._deep_merge(pol.DEFAULT_POLICY, data.get("policy") or {})
    try:
        pol.save_policy(merged)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "policy": pol.load_policy()})


@bp.route("/api/studio/spend")
def spend_get():
    """This month's approximate AI spend and the cap (see m2lab.spend). The key is never returned."""
    from m2lab import spend

    return jsonify(spend.summary(S(), pol.load_policy(), pol.audit_path(), refresh=request.args.get("refresh") == "1"))


@bp.route("/api/studio/spend", methods=["POST"])
def spend_save():
    """Save the monthly cap (dollars, 0 = none) and whether Studio pauses AI calls at the cap."""
    from m2lab import spend

    data = request.get_json(force=True, silent=True) or {}
    p = pol.load_policy()
    cap = data.get("cap", p["limits"].get("monthly_budget_usd", 0))
    try:
        cap = round(float(cap or 0), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "The cap must be a number of dollars, for example 4."}), 400
    p["limits"]["monthly_budget_usd"] = cap
    if "stop_at_cap" in data:
        p["limits"]["stop_at_monthly_cap"] = bool(data["stop_at_cap"])
    try:
        pol.save_policy(p)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(spend.summary(S(), pol.load_policy(), pol.audit_path()))


@bp.route("/api/studio/audit")
def audit_log():
    return jsonify(pol.read_audit(limit=min(max(request.args.get("limit", 100, type=int), 1), 500)))


@bp.route("/api/studio/connections")
def connections():
    from m2lab import mcp_bridge

    out = []
    names = {"guardrail": "Guardrail (privacy and safety)", "indexer": "Indexer (knowledge base)",
             "graph": "Knowledge graph", "document": "Document tools (OCR, tables)"}
    for key, label in names.items():
        out.append({"id": key, "name": label, "installed": mcp_bridge.available(key),
                    "used_for": {"guardrail": "Hides personal data before the model sees it",
                                 "indexer": "Makes processed files searchable in chat",
                                 "graph": "Links files, parts, revisions and standards",
                                 "document": "Optional extra tools for the agent"}[key]})
    from m2lab.scan import ocr_available

    out.append({"id": "ocr", "name": "Page scanner (OCR)", "installed": ocr_available(),
                "used_for": "Flattens phone photos of pages and reads their text on this computer"
                            + ("" if ocr_available() else ". Install with: pip install -e './studio[scan]'")})
    return jsonify(out)


@bp.route("/api/studio/pairing")
def pairing():
    # With pairing off there is no code to show, so answer instead of a 403 (under Docker the Mac's
    # own browser arrives from the bridge address, not from loopback). A remote device only gets here
    # paired (see _guard). A phone sees the phone code it already has, never the owner code.
    needed = pairing_required()
    level = access_level()
    if not level:
        abort(403)
    out = {"enabled": needed, "phone_access": phone_access_enabled(), "access": level,
           # the typed code pairs more phones, so only this computer sees it (a QR-paired phone never had it)
           "code": _pairing_code() if needed and level == "owner" else None,
           "owner_code": _owner_code() if needed and level == "owner" else None,
           "docker": Path("/.dockerenv").exists(),
           "hint": "Set M2LAB_PHONE_ACCESS=1 and HOST=0.0.0.0, then open http://<this-computer's-IP>:5001/pair?code=CODE on your phone."}
    if level == "owner":
        out["phones"] = _phones().devices()
        out["address"] = _phone_address()
    return jsonify(out)


def _phone_address() -> str:
    """Where phones reach this computer: the address you saved, else the one this page was opened on, else a guess."""
    saved = S().state_dir / "phone-address"
    if saved.exists():
        return saved.read_text().strip()
    host = request.host or ""
    if host and not pp.is_loopback_host(host):
        return host
    guess = pp.guess_address()
    port = os.environ.get("M2LAB_PUBLIC_PORT") or os.environ.get("PORT") or "5001"
    return f"{guess}:{port}" if guess else ""


def _owner_only():
    if access_level() != "owner":
        abort(403)


@bp.route("/api/studio/pairing/invite", methods=["POST"])
def pairing_invite():
    """A QR code for one phone: a link that works once, for ten minutes."""
    _owner_only()
    if not pairing_required():
        return jsonify({"error": "Phone access is off, so phones cannot reach this computer yet. Turn it on first (see the steps above)."}), 409
    data = request.get_json(force=True, silent=True) or {}
    address = pp.clean_address(str(data.get("address", "")))
    if not address:
        return jsonify({"error": "Type this computer's address, like 192.168.1.20:5001."}), 400
    if pp.is_loopback_host(address):
        return jsonify({"error": "That address only works on this computer. Use its Wi-Fi address, like 192.168.1.20:5001."}), 400
    if pp.kind_of(address) == "public":
        return jsonify({"error": "That is an internet address. Studio must never be open to the internet: use the "
                                 "Wi-Fi address (192.168.…) or your Tailscale address (100.…)."}), 400
    if ":" not in address.rsplit("]", 1)[-1]:
        address += ":" + (os.environ.get("M2LAB_PUBLIC_PORT") or "5001")
    saved = S().state_dir / "phone-address"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(address)
    token, expires = _phones().invite()
    url = f"http://{address}/pair?t={token}"
    return jsonify({"url": url, "qr": pp.qr_svg(url), "expires": expires, "kind": pp.kind_of(address),
                    "ttl": pp.INVITE_TTL})


@bp.route("/api/studio/pairing/phones/<pid>", methods=["DELETE"])
def pairing_remove(pid):
    _owner_only()
    if not _phones().remove(pid):
        abort(404)
    return jsonify({"ok": True})


@bp.route("/api/studio/pairing/unpair-all", methods=["POST"])
def pairing_unpair_all():
    """Every phone must pair again: QR-paired phones are forgotten and the typed pairing code changes."""
    _owner_only()
    n = _phones().remove_all()
    (S().state_dir / "pairing-code").unlink(missing_ok=True)
    return jsonify({"ok": True, "removed": n, "code": _pairing_code() if pairing_required() else None})


# ── backup and restore (owner only) ─────────────────────────────────────────
BACKUP_NAME = re.compile(r"m2lab-backup-[0-9-]{17}(-before-restore)?\.zip")


def _backup_list() -> list[dict]:
    folder = S().outbox / "backups"
    items = sorted(folder.glob("m2lab-backup-*.zip"), reverse=True) if folder.exists() else []
    return [{"name": p.name, "bytes": p.stat().st_size, "ts": p.stat().st_mtime} for p in items if BACKUP_NAME.fullmatch(p.name)][:20]


@bp.route("/api/studio/backups")
def backups_list():
    from m2lab import backup

    _owner_only()
    pend = backup.pending(S())
    return jsonify({"backups": _backup_list(), "folder": str(S().outbox / "backups"),
                    "pending": {"created": pend.get("created"), "files": len(pend.get("files", []))} if pend else None})


@bp.route("/api/studio/backups", methods=["POST"])
def backups_create():
    from m2lab import backup

    _owner_only()
    data = request.get_json(force=True, silent=True) or {}
    path = backup.create(S(), include_outputs=data.get("outputs", True) is not False)
    return jsonify({"ok": True, "name": path.name, "bytes": path.stat().st_size})


@bp.route("/api/studio/backups/<name>")
def backups_download(name: str):
    _owner_only()
    if not BACKUP_NAME.fullmatch(name):
        abort(404)
    return send_from_directory(S().outbox / "backups", name, as_attachment=True, mimetype="application/zip")


@bp.route("/api/studio/restore", methods=["POST"])
def restore_stage():
    """Check an uploaded backup now; it is put back the next time Studio starts, before any job runs."""
    import tempfile

    from m2lab import backup

    _owner_only()
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Choose a backup zip first."}), 400
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        f.save(tmp)
        manifest = backup.stage(S(), Path(tmp))
    except backup.BackupError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        os.unlink(tmp)
    return jsonify({"ok": True, "created": manifest.get("created"), "files": len(manifest.get("files", []))})


@bp.route("/api/studio/restore", methods=["DELETE"])
def restore_cancel():
    from m2lab import backup

    _owner_only()
    return jsonify({"ok": True, "cancelled": backup.cancel_pending(S())})


# ── background inbox worker (one process = one command to run everything) ─
_inbox_ref = None


def start_watcher() -> bool:
    global _watcher_started, _inbox_ref
    if _watcher_started or os.environ.get("M2LAB_EMBEDDED_WATCHER", "1") == "0":
        return _watcher_started
    try:
        from m2lab.pipeline import Pipeline
        from m2lab.watcher import Inbox
    except ImportError as exc:
        log.warning("M2Lab Studio inbox worker not started (agent runtime not installed: %s)", exc)
        return False
    s = S()
    # Built from the saved setup each time the inbox asks for it (after a setup change), but on the
    # folders this worker watches: moving the inbox itself needs a restart.
    _inbox_ref = Inbox(s, lambda: Pipeline(load_settings(inbox=str(s.inbox), outbox=str(s.outbox))))
    t = threading.Thread(target=_inbox_ref.run_forever, name="m2lab-inbox", daemon=True)
    t.start()
    _watcher_started = True
    log.info("M2Lab Studio inbox: watching %s", s.inbox)
    if pairing_required():
        print(f"\n📱 Other devices can reach this app, so they need pairing.\n"
              f"   Phones (scanning only): open /pair?code={_pairing_code()}\n"
              f"   This computer's own browser, if it is asked to pair (Docker): open /pair?code={_owner_code()}\n")
    return True


def apply_pending_restore() -> None:
    """A restore chosen in Settings is applied here, at start-up, before anything opens the databases."""
    from m2lab import backup

    try:
        done = backup.apply_pending(S())
    except Exception as exc:  # never stop Studio from starting; the backup is kept in outbox/backups
        log.error("Restoring the backup failed: %s. The backup is kept in the outbox's backups folder.", exc)
        return
    if done:
        log.info("Restored %s files from the backup of %s. The data from before is saved in %s",
                 done["restored"], done["created"], done["safety_backup"])


def _close_state_folder() -> None:
    """The state folder holds the key, codes and history: only the account that runs Studio may look inside."""
    folder = S().state_dir
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
    except OSError as exc:  # some shared disks have no permissions
        log.warning("Could not make %s private: %s", folder, exc)


def register(app) -> None:
    app.register_blueprint(bp)
    _close_state_folder()
    extensions.load(app, _owner_only, S)  # only those named in M2LAB_EXTENSIONS; see extensions.py
    if os.environ.get("FLASK_DEBUG", "0") != "1" or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        apply_pending_restore()
    # With the debug reloader, only the child process (WERKZEUG_RUN_MAIN) runs the worker.
    if os.environ.get("FLASK_DEBUG", "0") == "1" and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    start_watcher()
