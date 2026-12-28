"""Monthly AI spend: what Studio counted, what OpenRouter says, and the cap.

Two sources, both approximate:

* **Studio's own count.** Every cloud model call writes one audit line (see ``policy.audit``) with
  ``cost_usd``: OpenRouter's own figure for that call when the response carries it, otherwise an
  estimate from the public model prices and the token counts. Only calls made by this Studio count.
* **OpenRouter's figure for the key** (``GET https://openrouter.ai/api/v1/key``): ``usage_monthly``
  for the current UTC month and the key's own ``limit`` (for example 4 USD a month). It counts every
  app that uses the same key. The request sends the key as a bearer header and nothing else; no
  document content and no Studio data leave the computer. The key is never logged or returned.

The cap is the one set in Settings (``limits.monthly_budget_usd`` in the policy). With no cap there,
OpenRouter's monthly key limit is used, if the key has one. When OpenRouter cannot be reached, or the
policy keeps calls on this computer, Studio's own count is shown instead.
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import connections

KEY_URL = "https://openrouter.ai/api/v1/key"
LOOKUP_TTL = 120          # seconds a good OpenRouter answer is reused
FAIL_TTL = 60             # seconds before a failed lookup is tried again
MAX_BYTES = 256 * 1024
LEVELS = (100, 75, 50)    # gentle notices at these shares of the cap

_cache: dict[str, tuple[float, dict | None, str]] = {}  # by API key; in memory only, never written or logged
_cache_lock = threading.Lock()
_month_cache: dict[str, tuple[tuple, str, float]] = {}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 else None  # drop NaN, infinity and negatives


# ── cost of one call ────────────────────────────────────────────────────────
def call_cost(msg: Any, provider: str, model: str, usage: dict, outbox: Path | None = None) -> tuple[float | None, str]:
    """(USD, source) for one model call. source is ``openrouter`` (the provider's figure),
    ``estimate`` (public prices x tokens), ``local`` (free: runs on this computer) or ``unknown``."""
    if provider == "ollama":
        return 0.0, "local"
    meta = getattr(msg, "response_metadata", None) or {}
    cost = _num(meta.get("cost")) if isinstance(meta, dict) else None
    if cost is not None:
        return round(cost, 6), "openrouter"
    if provider != "openrouter" or outbox is None:
        return None, "unknown"
    try:
        from .models import list_models

        found, _ = list_models(outbox)
    except Exception:
        return None, "unknown"
    for m in found:
        if isinstance(m, dict) and m.get("id") == model:
            pin, pout = _num(m.get("in_price")), _num(m.get("out_price"))
            if pin is None or pout is None:
                break
            tin = usage.get("input_tokens") or 0
            tout = usage.get("output_tokens") or 0
            return round((tin * pin + tout * pout) / 1_000_000, 6), "estimate"
    return None, "unknown"


# ── Studio's own count ──────────────────────────────────────────────────────
def month_key(now: float | None = None) -> str:
    return time.strftime("%Y-%m", time.localtime(now))


def studio_month_spend(audit_path: Path, month: str | None = None) -> float:
    """Sum of ``cost_usd`` in the audit log for one month (YYYY-MM, local time). Cached by file stamp."""
    month = month or month_key()
    try:
        st = audit_path.stat()
    except OSError:
        return 0.0
    stamp = (st.st_mtime_ns, st.st_size)
    key = str(audit_path)
    hit = _month_cache.get(key)
    if hit and hit[0] == stamp and hit[1] == month:
        return hit[2]
    total = 0.0
    with open(audit_path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if f'"ts": "{month}' not in line or "cost_usd" not in line:
                continue
            try:
                total += _num(json.loads(line).get("cost_usd")) or 0.0
            except (json.JSONDecodeError, AttributeError):
                continue
    total = round(total, 6)
    _month_cache[key] = (stamp, month, total)
    return total


# ── OpenRouter's figure for the key ─────────────────────────────────────────
def _fetch_key_info(api_key: str) -> dict:
    req = urllib.request.Request(KEY_URL, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json",
                                                   "User-Agent": "m2lab-studio"})
    # KEY_URL is a fixed https address
    with urllib.request.urlopen(req, timeout=6) as r:  # noqa: S310  # nosec B310
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("answer too large")
    return json.loads(body)


def forget_key_info() -> None:
    """Drop the cached answers, and the keys they are filed under, when the person deletes the key."""
    with _cache_lock:
        _cache.clear()


def openrouter_key_info(api_key: str, fetch: Callable[[str], dict] | None = None, refresh: bool = False) -> tuple[dict | None, str]:
    """(info, reason). info holds only the numbers Studio shows; reason explains a missing answer
    in plain words. Exceptions never carry the key out of here."""
    if not api_key:
        return None, "No OpenRouter key is saved."
    now = time.time()
    with _cache_lock:
        hit = _cache.get(api_key)
    if hit and not refresh and now - hit[0] < (LOOKUP_TTL if hit[1] else FAIL_TTL):
        return hit[1], hit[2]
    info, reason = None, ""
    try:
        data = ((fetch or _fetch_key_info)(api_key) or {}).get("data") or {}
        if not isinstance(data, dict):
            raise ValueError("unexpected answer")
        info = {
            "usage_monthly": _num(data.get("usage_monthly")),
            "usage": _num(data.get("usage")),
            "limit": _num(data.get("limit")),
            "limit_remaining": _num(data.get("limit_remaining")),
            "limit_reset": data.get("limit_reset") if data.get("limit_reset") in {"daily", "weekly", "monthly"} else None,
            "is_free_tier": bool(data.get("is_free_tier")),
        }
        if info["usage_monthly"] is None:
            info, reason = None, "OpenRouter did not report this month's use."
    except urllib.error.HTTPError as exc:
        reason = "OpenRouter did not accept the key." if exc.code in (401, 403) else f"OpenRouter answered with an error ({exc.code})."
    except Exception:  # offline, DNS, timeout, bad JSON: never show details that could hold the key
        reason = "OpenRouter could not be reached."
    with _cache_lock:
        _cache[api_key] = (now, info, reason)
    return info, reason


# ── the summary the UI shows ────────────────────────────────────────────────
def level_for(pct: float | None) -> int:
    if pct is None:
        return 0
    return next((lv for lv in LEVELS if pct >= lv), 0)


def _active(settings, policy: dict) -> bool:
    """Is the model in Settings one that can cost money now? Not without a key, not on this computer, and not when the policy forbids it."""
    from . import policy as pol

    base = getattr(settings, "base_url", "") or ""
    if not getattr(settings, "agent_enabled", bool(settings.api_key)) or pol.runs_here(settings.provider, settings.model, base):
        return False
    return pol.decide(policy, settings.provider, settings.model, None, base).allowed


def others(settings, policy: dict) -> list[dict]:
    """What the connections an extension added have spent, each against its own limit. It is only shown: none of it counts
    toward Studio's cap, and none of the cap applies to it."""
    out = []
    for provider, d in connections.spending(settings, policy):
        spent, cap = _num(d.get("spent")) or 0.0, _num(d.get("cap")) or None
        pct = round(min(spent / cap * 100, 999), 1) if cap else None
        out.append({"id": provider, "name": str(d.get("name") or provider)[:20], "spent": spent, "cap": cap, "pct": pct, "level": level_for(pct),
                    "renews": str(d.get("renews") or "")[:30], "open": str(d.get("open") or "")[:31]})
    return out


def summary(settings, policy: dict, audit_path: Path, fetch: Callable[[str], dict] | None = None,
            refresh: bool = False) -> dict:
    lim = policy.get("limits", {})
    own_cap = _num(lim.get("monthly_budget_usd")) or None
    studio = studio_month_spend(audit_path)
    out: dict[str, Any] = {
        "month": month_key(), "studio_spent": studio, "cap": own_cap, "cap_source": "studio" if own_cap else None,
        "stop_at_cap": bool(lim.get("stop_at_monthly_cap", True)), "openrouter": None, "openrouter_note": "",
        "spent": studio, "spent_source": "studio", "provider": settings.provider,
        "active": _active(settings, policy), "others": others(settings, policy),
    }
    if settings.provider != "openrouter":
        out["openrouter_note"] = "Your model runs on this computer, so there is nothing to pay." if settings.provider == "ollama" else ""
    elif policy.get("mode") != "standard":
        out["openrouter_note"] = "Not checked with OpenRouter: your policy keeps calls on this computer."
    else:
        info, reason = openrouter_key_info(settings.api_key, fetch=fetch, refresh=refresh)
        out["openrouter"], out["openrouter_note"] = info, reason
        if info:
            out["spent"], out["spent_source"] = info["usage_monthly"], "openrouter"
            if not own_cap and info["limit"] and info["limit_reset"] == "monthly":
                out["cap"], out["cap_source"] = info["limit"], "openrouter"
    cap = out["cap"]
    out["pct"] = round(min(out["spent"] / cap * 100, 999), 1) if cap else None
    out["level"] = level_for(out["pct"])
    return out


def cap_reached(settings, policy: dict, audit_path: Path) -> str | None:
    """Reason to stop a cloud call because Studio's own count reached the monthly cap, else None.

    Uses only the local audit count (no network on the call path). OpenRouter enforces its own key
    limit on its side as well.
    """
    lim = policy.get("limits", {})
    cap = _num(lim.get("monthly_budget_usd"))
    if not cap or not lim.get("stop_at_monthly_cap", True) or settings.provider in {"ollama"}:
        return None
    spent = studio_month_spend(audit_path)
    if spent >= cap:
        return (f"Monthly cap reached: about ${spent:.2f} of ${cap:.2f} spent this month. "
                "Raise the cap in Settings, or wait for next month.")
    return None
