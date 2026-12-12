"""Targeted re-check: after a correction the Reviewer decides again on one issue, not the whole file."""

from __future__ import annotations

import json

import pytest

from tests.test_eyes import H, openrouter, web  # noqa: F401  (fixtures)


def test_parse_keeps_known_statuses():
    from m2lab.recheck import parse

    assert parse('{"status": "resolved", "note": "The value reads 0.5 now."}') == {"status": "resolved", "note": "The value reads 0.5 now."}
    out = parse('ok {"status": "changed", "note": "n", "title": "Unit is wrong", "severity": "minor"}')
    assert out["title"] == "Unit is wrong" and out["severity"] == "minor"
    assert parse('{"status": "maybe"}')["status"] == "still_holds"
    assert "title" not in parse('{"status": "resolved", "title": "x"}')
    with pytest.raises(ValueError):
        parse("not json")


def test_recheck_sends_only_this_issue_with_the_corrected_text(web, env, monkeypatch):
    from tests.test_studio_web import _finished

    import m2lab.recheck as rc
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings

    d = _finished(env, "job-rc")
    url = "/api/studio/jobs/job-rc/findings/A1/recheck"
    plan = web.get(url).get_json()
    assert plan["can"] and plan["passages"] == 1 and plan["corrected"] == 0 and plan["model"] == "deepseek/deepseek-v4-pro"
    assert plan["est_usd"] < 0.01

    web.post("/api/studio/jobs/job-rc/evidence/F1:T78/text", headers=H, json={"text": "The population fell sharply"})
    assert web.get(url).get_json()["corrected"] == 1

    sent = {}

    def fake(settings, policy, finding, passages, **kw):
        sent.update(model=settings.model, finding=finding["id"], passages=passages)
        return {"status": "resolved", "note": "The corrected passage reads normally."}

    monkeypatch.setattr(rc, "recheck", fake)
    assert web.post(url, json={}).status_code == 403  # CSRF header required
    r = web.post(url, headers=H)
    assert r.status_code == 200, r.get_json()
    assert sent["finding"] == "A1" and sent["model"] == "deepseek/deepseek-v4-pro"
    assert sent["passages"]["F1:T78"]["now"] == "The population fell sharply" and sent["passages"]["F1:T78"]["corrected"]
    saved = json.loads((d / "result.json").read_text())["findings"][0]
    assert saved["recheck"]["status"] == "resolved" and saved["recheck"]["basis"] == {"F1:T78": "The population fell sharply"}
    assert "review" not in saved  # nothing is decided for the person
    titles = [e["title"] for e in Ledger(load_settings().ledger_db).events("job-rc")]
    assert any("Reviewer re-checked one issue: the issue is resolved" in t for t in titles)


def test_recheck_needs_a_model_and_cited_text(env):
    flask = pytest.importorskip("flask")  # noqa: F841
    import sys
    from pathlib import Path

    from tests.test_studio_web import _finished

    client = Path(__file__).resolve().parents[2] / "client"
    sys.path.insert(0, str(client))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(client / "templates"), static_folder=str(client / "static"))
    app.register_blueprint(studio_routes.bp)
    w = app.test_client()
    _finished(env, "job-rc2")
    plan = w.get("/api/studio/jobs/job-rc2/findings/A1/recheck").get_json()
    assert plan["can"] is False and "Connect a model" in plan["reason"]  # tests run with no AI
    assert w.post("/api/studio/jobs/job-rc2/findings/A1/recheck", headers=H).status_code == 409
