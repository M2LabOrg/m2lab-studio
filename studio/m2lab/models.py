"""OpenRouter model catalogue: list models by name, save them by ID.

People see names like "DeepSeek: DeepSeek V4 Pro" on openrouter.ai, but the
API needs IDs like ``deepseek/deepseek-v4-pro``. This module fetches the
public model list (no key and no user data are sent), caches it for a day,
and turns whatever the user typed into a valid ID when it can.
"""
from __future__ import annotations

import difflib
import json
import re
import time
import urllib.request
from pathlib import Path

MODELS_URL = "https://openrouter.ai/api/v1/models"
CACHE_TTL = 24 * 3600
MAX_BYTES = 8 * 1024 * 1024
EXAMPLE_ID = "deepseek/deepseek-v4-pro"
ID_SHAPE = re.compile(r"^[a-z0-9][a-z0-9._-]*/[A-Za-z0-9._:-]+$")


BATCH_SUFFIX = ":batch"


def is_batch(model_id: str) -> bool:
    """Batch variants answer within hours, not seconds, and keep data for 30 days, so Studio never uses them.

    https://openrouter.ai/docs/guides/features/batch-api
    """
    return (model_id or "").endswith(BATCH_SUFFIX)


def _cache_file(outbox: Path) -> Path:
    return Path(outbox) / ".state" / "openrouter-models.json"


def _price(v) -> float | None:
    """OpenRouter prices are dollars per token as strings; return $ per million."""
    try:
        return round(float(v) * 1_000_000, 4)
    except (TypeError, ValueError):
        return None


def slim(raw: dict) -> dict | None:
    mid = raw.get("id")
    if not isinstance(mid, str) or not ID_SHAPE.match(mid):
        return None
    name = raw.get("name") if isinstance(raw.get("name"), str) else mid
    pricing = raw.get("pricing") or {}
    arch = raw.get("architecture") or {}
    mods = arch.get("input_modalities") or []
    params = raw.get("supported_parameters")
    return {
        "id": mid,
        "name": name[:120],
        "context": raw.get("context_length") if isinstance(raw.get("context_length"), int) else None,
        "in_price": _price(pricing.get("prompt")),
        "out_price": _price(pricing.get("completion")),
        "vision": "image" in mods,
        # the review agent works by calling tools; None when OpenRouter does not say
        "tools": "tools" in params if isinstance(params, list) and params else None,
    }


def _fetch() -> list[dict]:
    req = urllib.request.Request(MODELS_URL, headers={"Accept": "application/json", "User-Agent": "m2lab-studio"})
    # MODELS_URL is a fixed https address
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310  # nosec B310
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("model list too large")
    data = json.loads(body).get("data") or []
    out = [m for m in (slim(x) for x in data if isinstance(x, dict)) if m]
    out.sort(key=lambda m: m["name"].lower())
    return out


def list_models(outbox: Path, refresh: bool = False, fetch=None) -> tuple[list[dict], str]:
    """Return (models, source) where source is live, cache, stale or unavailable."""
    path = _cache_file(outbox)
    cached: dict = {}
    try:
        cached = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        cached = {}
    fresh = cached.get("models") and time.time() - cached.get("ts", 0) < CACHE_TTL
    if fresh and not refresh:
        return cached["models"], "cache"
    try:
        models = (fetch or _fetch)()
        if models:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"ts": time.time(), "models": models}))
            return models, "live"
    except Exception:
        pass
    if cached.get("models"):
        return cached["models"], "stale"
    return [], "unavailable"


def accepts_images(outbox: Path, model_id: str) -> bool | None:
    """Whether an OpenRouter model reads images, from the public model list (cached for a day).

    None when the model or the list is unknown, so callers keep their default.
    """
    found, _ = list_models(outbox)
    for m in found:
        if isinstance(m, dict) and m.get("id") == model_id:
            return bool(m.get("vision"))
    return None


def _norm(s: str) -> str:
    s = s.lower()
    if ":" in s and "/" not in s:  # "DeepSeek: DeepSeek V4 Pro" -> "deepseek v4 pro"
        s = s.split(":", 1)[1]
    return re.sub(r"[^a-z0-9]+", "", s)


def resolve(text: str, models: list[dict]) -> tuple[str | None, list[dict]]:
    """Map what the user typed to a model ID.

    Returns (id, suggestions). id is None when nothing matches clearly;
    suggestions then holds up to three close models.
    """
    t = (text or "").strip()
    if not t:
        return None, []
    ids = {m["id"]: m for m in models}
    # a batch model becomes its normal version, whether it came as an ID or as a name ending in "(batch)"
    for end in (BATCH_SUFFIX, "(batch)"):
        if t.lower().endswith(end):
            t = t[:-len(end)].rstrip()
    models = [m for m in models if not is_batch(m["id"])]
    if t in ids:
        return t, []
    low = t.lower()
    for m in models:
        if m["id"].lower() == low or m["name"].lower() == low:
            return m["id"], []
    key = _norm(t)
    hits = [m for m in models if key and key in (_norm(m["name"]), _norm(m["id"].split("/", 1)[-1]))]
    if len(hits) == 1:
        return hits[0]["id"], []
    if not hits:  # e.g. "DeepSeek V4 Pro 0423": try without trailing date/version tokens
        words = t.split()
        while len(words) > 1 and not hits:
            words = words[:-1]
            k = _norm(" ".join(words))
            hits = [m for m in models if k == _norm(m["name"]) or k == _norm(m["id"].split("/", 1)[-1])]
        if len(hits) == 1:
            return hits[0]["id"], []
    pool = {_norm(m["name"]): m for m in models}
    pool.update({_norm(m["id"]): m for m in models})
    close = difflib.get_close_matches(key, list(pool), n=6, cutoff=0.5)
    seen, sugg = set(), []
    for c in hits + [pool[c] for c in close]:
        if c["id"] not in seen:
            seen.add(c["id"])
            sugg.append(c)
    return None, sugg[:3]


def explain(text: str, suggestions: list[dict]) -> str:
    if suggestions:
        opts = ", ".join(f"{m['name']} ({m['id']})" for m in suggestions)
        return f'"{text}" is not an OpenRouter model ID. Did you mean: {opts}? Pick one from the list.'
    return (f'"{text}" is not an OpenRouter model ID. Pick a model from the list, '
            f"or type an ID in the form provider/model, for example {EXAMPLE_ID}.")
