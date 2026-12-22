"""OpenRouter model picker: names in, IDs out, helpful errors, no network."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

RAW = [
    {"id": "deepseek/deepseek-v4-pro", "name": "DeepSeek: DeepSeek V4 Pro", "context_length": 163840,
     "pricing": {"prompt": "0.0000004", "completion": "0.0000016"},
     "architecture": {"input_modalities": ["text"]}},
    {"id": "deepseek/deepseek-v4-flash", "name": "DeepSeek: DeepSeek V4 Flash", "context_length": 163840,
     "pricing": {"prompt": "0.0000001", "completion": "0.0000004"}, "architecture": {"input_modalities": ["text"]}},
    {"id": "anthropic/claude-sonnet-4.5", "name": "Anthropic: Claude Sonnet 4.5", "context_length": 1000000,
     "pricing": {"prompt": "0.000003", "completion": "0.000015"},
     "architecture": {"input_modalities": ["text", "image"]}},
    {"id": "../evil", "name": "bad id is dropped"},
]


def models():
    from m2lab.models import slim

    return [m for m in (slim(x) for x in RAW) if m]


def test_slim_keeps_ids_prices_and_vision():
    ms = models()
    assert [m["id"] for m in ms] == ["deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-flash", "anthropic/claude-sonnet-4.5"]
    assert ms[0]["in_price"] == 0.4 and ms[0]["out_price"] == 1.6 and ms[0]["vision"] is False
    assert ms[2]["vision"] is True


@pytest.mark.parametrize("typed", ["deepseek/deepseek-v4-pro", "DeepSeek: DeepSeek V4 Pro", "DeepSeek V4 Pro",
                                   "deepseek v4 pro", "DeepSeek V4 Pro 0423", "deepseek-v4-pro"])
def test_resolve_names_to_ids(typed):
    from m2lab.models import resolve

    assert resolve(typed, models()) == ("deepseek/deepseek-v4-pro", [])


def test_unknown_name_gets_suggestions_and_example():
    from m2lab.models import EXAMPLE_ID, explain, resolve

    mid, sugg = resolve("DeepSeek V4", models())
    assert mid is None and {m["id"] for m in sugg} >= {"deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-flash"}
    assert "Did you mean" in explain("DeepSeek V4", sugg)
    assert EXAMPLE_ID in explain("zzz", [])


def test_list_models_caches_and_falls_back(env):
    from m2lab.models import list_models

    out = env / "outbox"
    assert list_models(out) == ([], "unavailable")  # network is off in tests
    ms, src = list_models(out, fetch=models)
    assert src == "live" and len(ms) == 3
    assert list_models(out)[1] == "cache"
    cache = out / ".state" / "openrouter-models.json"
    data = json.loads(cache.read_text())
    data["ts"] = 0
    cache.write_text(json.dumps(data))
    assert list_models(out)[1] == "stale"  # fetch fails, old list still served


CLIENT = Path(__file__).resolve().parents[2] / "client"
H = {"X-M2Lab": "1"}


@pytest.fixture()
def web(env, monkeypatch):
    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    monkeypatch.delenv("M2LAB_LLM_PROVIDER", raising=False)
    sys.path.insert(0, str(CLIENT))
    import m2lab.models as om
    import studio_routes

    monkeypatch.setattr(om, "_fetch", models)
    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def test_models_route_and_setup_saves_id(web):
    r = web.get("/api/studio/models").get_json()
    assert r["source"] == "live" and "Anthropic: Claude Sonnet 4.5" in {m["name"] for m in r["models"]}
    key = {"provider": "openrouter", "api_key": "sk-or-v1-" + "a" * 40}
    r = web.post("/api/studio/setup", headers=H, json={**key, "model": "DeepSeek V4 Pro 0423"})
    assert r.status_code == 200 and r.get_json()["note"] == "Saved as deepseek/deepseek-v4-pro."
    assert web.get("/api/studio/state").get_json()["settings"]["model"] == "deepseek/deepseek-v4-pro"
    r = web.post("/api/studio/setup", headers=H, json={**key, "model": "Totally Unknown Model"})
    assert r.status_code == 400 and "not an OpenRouter model ID" in r.get_json()["error"]


def test_offline_policy_skips_catalog(web, env):
    (env / "policy.yaml").write_text(json.dumps({"mode": "offline"}))
    assert web.get("/api/studio/models").get_json() == {"models": [], "source": "off"}
    r = web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "model": "DeepSeek V4 Pro"})
    assert r.status_code == 400 and "deepseek/deepseek-v4-pro" in r.get_json()["error"]


def test_page_images_only_go_to_models_that_read_them(env, tmp_path):
    """A text-only model was sent two full-size page images (~4 MB) with every agent call."""
    from m2lab.agent import _model_reads_images
    from m2lab.models import _cache_file, accepts_images
    from m2lab.settings import Settings

    out = tmp_path / "outbox"
    assert accepts_images(out, "deepseek/deepseek-v4-pro") is None  # list unavailable (no network in tests)
    _cache_file(out).parent.mkdir(parents=True, exist_ok=True)
    _cache_file(out).write_text(json.dumps({"ts": time.time(), "models": models()}))
    assert accepts_images(out, "deepseek/deepseek-v4-pro") is False
    assert accepts_images(out, "anthropic/claude-sonnet-4.5") is True
    assert accepts_images(out, "someone/unknown") is None

    def s(provider, model):
        return Settings(provider=provider, model=model, outbox=out)

    assert _model_reads_images(s("openrouter", "deepseek/deepseek-v4-pro")) is False
    assert _model_reads_images(s("openrouter", "anthropic/claude-sonnet-4.5")) is True
    assert _model_reads_images(s("openrouter", "someone/unknown")) is True  # unknown: keep the user's setting
    assert _model_reads_images(s("ollama", "llava")) is True


FLASH = "deepseek/deepseek-v4-flash"
BATCH = {"id": FLASH + ":batch", "name": "DeepSeek: DeepSeek V4 Flash (batch)", "context": 1, "in_price": 0.05,
         "out_price": 0.14, "vision": False, "tools": True}


def test_slim_says_whether_a_model_can_use_tools():
    from m2lab.models import slim

    raw = {"id": "a/b", "name": "B"}
    assert slim(raw)["tools"] is None
    assert slim({**raw, "supported_parameters": ["tools", "temperature"]})["tools"] is True
    assert slim({**raw, "supported_parameters": ["temperature"]})["tools"] is False


@pytest.mark.parametrize("typed", [FLASH + ":batch", "DeepSeek: DeepSeek V4 Flash (batch)", "DeepSeek V4 Flash (batch)"])
def test_batch_models_become_their_normal_version(typed):
    from m2lab.models import resolve

    assert resolve(typed, models() + [BATCH]) == (FLASH, [])


def test_batch_without_a_normal_version_is_never_suggested():
    from m2lab.models import resolve

    mid, sugg = resolve("x/only:batch", [{**BATCH, "id": "x/only:batch", "name": "Only (batch)"}])
    assert mid is None and sugg == []


def test_setup_saves_the_normal_version_and_leaves_out_pricier_backups(web, monkeypatch):
    """Changing to a cheaper main model used to block saving because an old backup now cost more."""
    import m2lab.models as om

    monkeypatch.setattr(om, "_fetch", lambda: models() + [BATCH])
    r = web.post("/api/studio/setup", headers=H, json={
        "provider": "openrouter", "api_key": "sk-or-v1-" + "a" * 40, "model": FLASH + ":batch",
        "fallback_models": ["deepseek/deepseek-v4-pro"]})
    body = r.get_json()
    assert r.status_code == 200, body
    assert body["settings"]["model"] == FLASH and body["settings"]["fallback_models"] == []
    assert "normal version" in body["note"] and "DeepSeek V4 Pro" in body["note"]
