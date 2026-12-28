"""Monthly spend: Studio's own count, OpenRouter's key figure, the cap, notices and the key's safety."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
from types import SimpleNamespace

import pytest
from m2lab import policy as pol
from m2lab import spend

KEY = "sk-or-v1-" + "b" * 40


def _settings(provider="openrouter", key=KEY, outbox=None, model="deepseek/deepseek-v4-pro"):
    return SimpleNamespace(provider=provider, api_key=key, model=model, outbox=outbox)


def _key_answer(usage_monthly=1.0, limit=4.0, reset="monthly"):
    return {"data": {"label": "sk-or-v1-b...", "usage": 9.5, "usage_monthly": usage_monthly, "limit": limit,
                     "limit_remaining": None if limit is None else limit - usage_monthly, "limit_reset": reset,
                     "is_free_tier": False}}


def _write_audit(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_call_cost_prefers_openrouter_figure_then_estimate(tmp_path, env):
    msg = SimpleNamespace(response_metadata={"cost": 0.0123})
    assert spend.call_cost(msg, "openrouter", "x/y", {}, tmp_path) == (0.0123, "openrouter")
    assert spend.call_cost(None, "ollama", "llama", {"input_tokens": 9}, tmp_path) == (0.0, "local")
    cache = tmp_path / ".state" / "openrouter-models.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"ts": time.time(), "models": [{"id": "x/y", "name": "Y", "in_price": 1.0, "out_price": 4.0}]}))
    cost, src = spend.call_cost(SimpleNamespace(response_metadata={}), "openrouter", "x/y",
                                {"input_tokens": 100_000, "output_tokens": 10_000}, tmp_path)
    assert src == "estimate" and cost == pytest.approx(0.14)
    assert spend.call_cost(None, "openrouter", "not/known", {}, tmp_path) == (None, "unknown")


def test_studio_month_spend_counts_this_month_only(tmp_path):
    month = spend.month_key()
    path = tmp_path / "llm-audit.jsonl"
    _write_audit(path, [{"ts": f"{month}-01T10:00:00", "cost_usd": 0.5}, {"ts": f"{month}-02T10:00:00", "cost_usd": 0.25},
                        {"ts": "2001-01-01T10:00:00", "cost_usd": 9.0}, {"ts": f"{month}-03T10:00:00", "blocked": True}])
    assert spend.studio_month_spend(path) == pytest.approx(0.75)
    assert spend.studio_month_spend(tmp_path / "missing.jsonl") == 0.0


def test_summary_uses_openrouter_and_its_monthly_limit(tmp_path, env):
    s = spend.summary(_settings(), pol.load_policy(), tmp_path / "a.jsonl", fetch=lambda k: _key_answer(2.0, 4.0))
    assert s["spent_source"] == "openrouter" and s["spent"] == 2.0
    assert s["cap"] == 4.0 and s["cap_source"] == "openrouter" and s["pct"] == 50.0 and s["level"] == 50
    assert KEY not in json.dumps(s)


def test_own_cap_wins_and_levels(tmp_path, env):
    p = pol.load_policy()
    p["limits"]["monthly_budget_usd"] = 2.0
    spend._cache.clear()
    s = spend.summary(_settings(), p, tmp_path / "a.jsonl", fetch=lambda k: _key_answer(1.6, 4.0))
    assert s["cap"] == 2.0 and s["cap_source"] == "studio" and s["level"] == 75
    assert spend.level_for(49.9) == 0 and spend.level_for(100) == 100 and spend.level_for(None) == 0


def test_offline_falls_back_to_studio_count_without_leaking_key(tmp_path, env):
    month = spend.month_key()
    audit = tmp_path / "a.jsonl"
    _write_audit(audit, [{"ts": f"{month}-01T10:00:00", "cost_usd": 0.4}])

    def boom(key):
        raise OSError(f"network down for {key}")

    s = spend.summary(_settings(), pol.load_policy(), audit, fetch=boom)
    assert s["spent_source"] == "studio" and s["spent"] == pytest.approx(0.4) and s["cap"] is None
    assert s["openrouter_note"] == "OpenRouter could not be reached." and KEY not in json.dumps(s)

    def denied(key):
        raise urllib.error.HTTPError("https://openrouter.ai/api/v1/key", 401, "no", {}, None)

    s = spend.summary(_settings(key=KEY + "x"), pol.load_policy(), audit, fetch=denied)
    assert s["openrouter_note"] == "OpenRouter did not accept the key."


def test_policy_mode_local_only_skips_lookup(tmp_path, env):
    p = pol.load_policy()
    p["mode"] = "local-only"

    def never(key):
        raise AssertionError("must not call OpenRouter")

    s = spend.summary(_settings(), p, tmp_path / "a.jsonl", fetch=never)
    assert s["spent_source"] == "studio" and "keeps calls on this computer" in s["openrouter_note"]


def test_cap_reached_blocks_cloud_calls(tmp_path, env):
    month = spend.month_key()
    audit = tmp_path / "a.jsonl"
    _write_audit(audit, [{"ts": f"{month}-01T10:00:00", "cost_usd": 4.2}])
    p = pol.load_policy()
    assert spend.cap_reached(_settings(), p, audit) is None  # no cap set
    p["limits"]["monthly_budget_usd"] = 4
    assert "Monthly cap reached" in spend.cap_reached(_settings(), p, audit)
    assert spend.cap_reached(_settings(provider="ollama"), p, audit) is None
    p["limits"]["stop_at_monthly_cap"] = False
    assert spend.cap_reached(_settings(), p, audit) is None


def test_gated_invoke_stops_at_cap(env, monkeypatch):
    from m2lab import llm
    from m2lab.settings import load_settings

    s = load_settings()
    s.provider, s.model, s.api_key = "openrouter", "x/y", KEY
    p = pol.load_policy()
    p["limits"]["monthly_budget_usd"] = 1
    _write_audit(pol.audit_path(), [{"ts": f"{spend.month_key()}-01T10:00:00", "cost_usd": 1.5}])
    monkeypatch.setattr(llm, "make_model", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call at cap")))
    with pytest.raises(pol.PolicyViolation, match="Monthly cap reached"):
        llm.gated_invoke(s, p, "hi", purpose="test")
    assert '"monthly cap reached"' in pol.audit_path().read_text()


def test_policy_validates_cap(tmp_path):
    p = pol.load_policy(tmp_path / "none.yaml")
    p["limits"]["monthly_budget_usd"] = -1
    with pytest.raises(ValueError):
        pol.validate_policy(p)
    p["limits"]["monthly_budget_usd"] = 4.5
    pol.validate_policy(p)


flask = pytest.importorskip("flask")


@pytest.fixture()
def web(env, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    client = Path(__file__).resolve().parents[2] / "client"
    sys.path.insert(0, str(client))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(client / "templates"), static_folder=str(client / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def test_spend_api_save_cap_and_key_stays_hidden(web):
    H = {"X-M2Lab": "1"}
    web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "api_key": KEY, "model": "anthropic/claude-sonnet-4.5"})
    r = web.get("/api/studio/spend")
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and KEY not in body and "b" * 20 not in body
    d = r.get_json()
    assert d["spent_source"] == "studio" and d["spent"] == 0
    assert web.post("/api/studio/spend", json={"cap": 4}).status_code == 403  # CSRF header needed
    assert web.post("/api/studio/spend", headers=H, json={"cap": "lots"}).status_code == 400
    d = web.post("/api/studio/spend", headers=H, json={"cap": 4, "stop_at_cap": False}).get_json()
    assert d["cap"] == 4 and d["cap_source"] == "studio" and d["stop_at_cap"] is False
    assert pol.load_policy()["limits"]["monthly_budget_usd"] == 4


# ── what the ring shows ──
class Other:
    provider = "other"

    def __init__(self, said):
        self.said = said

    def spending(self, settings, policy):
        if isinstance(self.said, Exception):
            raise self.said
        return self.said


@pytest.fixture()
def other():
    from m2lab import connections

    yield lambda said: connections.add(Other(said))
    connections.remove("other")


def test_the_ring_is_there_only_while_the_model_can_cost_money(tmp_path, env):
    def active(policy=None, **kw):
        return spend.summary(_settings(**kw), policy or pol.load_policy(), tmp_path / "a.jsonl", fetch=lambda k: _key_answer())["active"]

    assert active() and not active(key="") and not active(provider="none", key="") and not active(provider="ollama", model="qwen3:8b")
    for mode in ("local-only", "offline"):
        assert not active(pol.load_policy() | {"mode": mode})


def test_a_connection_shows_its_own_spend_apart_from_the_cap(tmp_path, env, other):
    p = pol.load_policy()
    p["limits"]["monthly_budget_usd"] = 4
    audit = tmp_path / "a.jsonl"
    before = spend.summary(_settings(), p, audit, fetch=lambda k: _key_answer())
    assert before["others"] == []
    other({"name": "Other", "spent": 60, "cap": 80, "renews": "5 January", "open": "other"})
    after = spend.summary(_settings(), p, audit, fetch=lambda k: _key_answer())
    assert after["others"] == [{"id": "other", "name": "Other", "spent": 60.0, "cap": 80.0, "pct": 75.0, "level": 75, "renews": "5 January", "open": "other"}]
    assert {**after, "others": []} == before and spend.cap_reached(_settings(), p, audit) is None


@pytest.mark.parametrize("said", [None, RuntimeError("broken"), "nonsense"])
def test_a_connection_not_in_use_or_broken_is_left_out(tmp_path, env, other, said):
    other(said)
    assert spend.summary(_settings(), pol.load_policy(), tmp_path / "a.jsonl", fetch=lambda k: _key_answer())["others"] == []
