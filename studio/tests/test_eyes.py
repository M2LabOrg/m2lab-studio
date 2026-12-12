"""The eyes model: a second, image-capable model that looks at pages for a text-only thinking model."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

MODELS = [
    {"id": "deepseek/deepseek-v4-pro", "name": "DeepSeek: V4 Pro", "context": 1_000_000, "in_price": 0.55, "out_price": 2.0, "vision": False},
    {"id": "deepseek/deepseek-v4.1-flash", "name": "DeepSeek: V4.1 Flash", "context": 1_000_000, "in_price": 0.15, "out_price": 0.6, "vision": True},
]


@pytest.fixture()
def openrouter(env, monkeypatch):
    import m2lab.models as om

    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("M2LAB_MODEL", "deepseek/deepseek-v4-pro")
    monkeypatch.setattr(om, "_fetch", lambda: [dict(m) for m in MODELS])
    return env


def test_eyes_model_is_chosen_only_when_it_sees_images(openrouter, monkeypatch):
    from m2lab.eyes import estimate_usd, eyes_settings, separate_eyes
    from m2lab.settings import load_settings

    s = load_settings()
    assert eyes_settings(s) is None  # a text-only model and no eyes: nothing can look at pages
    assert not separate_eyes(s)

    s = load_settings(vision_model="deepseek/deepseek-v4.1-flash")
    e = eyes_settings(s)
    assert e.model == "deepseek/deepseek-v4.1-flash" and s.model == "deepseek/deepseek-v4-pro"
    assert separate_eyes(s)
    assert "eyes: deepseek/deepseek-v4.1-flash" in s.describe_model()
    assert 0 < estimate_usd(s, e.model) < 0.01  # one page costs less than a cent

    assert eyes_settings(load_settings(vision_model="deepseek/deepseek-v4.1-flash", vision=False)) is None
    monkeypatch.setenv("M2LAB_MODEL", "deepseek/deepseek-v4.1-flash")
    s = load_settings()
    assert eyes_settings(s).model == s.model and not separate_eyes(s)  # one model that sees images


def test_brief_carries_what_the_eyes_saw_not_the_pictures(openrouter):
    from m2lab.agent import JobContext, build_brief
    from m2lab.settings import load_settings

    s = load_settings(vision_model="deepseek/deepseek-v4.1-flash")
    ctx = JobContext(job_id="j1", files=[], findings=[])
    msg = build_brief(ctx, s, seen=["What the eyes model saw on page 3: a chart of growth rate against pressure"])
    blocks = msg.content
    assert not any(b.get("type") == "image_url" for b in blocks)
    assert "growth rate against pressure" in blocks[0]["text"]


def test_parse_look_keeps_known_passages_only():
    from m2lab.eyes import parse_look

    text = 'Sure! {"readings": [{"id": "F1:T78", "text": "The population fell"}, {"id": "F9:X1", "text": "made up"}],' \
           ' "issue_holds": "no", "note": "The page reads fine."}'
    out = parse_look(text, {"F1:T78"})
    assert out == {"readings": {"F1:T78": "The population fell"}, "holds": "no", "note": "The page reads fine."}
    assert parse_look('{"issue_holds": "perhaps"}', set())["holds"] == "unsure"
    with pytest.raises(ValueError):
        parse_look("no json here", set())


@pytest.fixture()
def web(openrouter, monkeypatch):
    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    client = Path(__file__).resolve().parents[2] / "client"
    sys.path.insert(0, str(client))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(client / "templates"), static_folder=str(client / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


H = {"X-M2Lab": "1"}


def test_settings_save_the_eyes_model_and_refuse_a_text_only_one(web):
    from m2lab.settings import load_settings

    r = web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "model": "deepseek/deepseek-v4-pro",
                                                       "vision_model": "DeepSeek V4 Pro"})
    assert r.status_code == 400 and "reads text only" in r.get_json()["error"]
    r = web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "model": "deepseek/deepseek-v4-pro",
                                                       "vision_model": "DeepSeek: V4.1 Flash"})
    assert r.status_code == 200 and r.get_json()["settings"]["vision_model"] == "deepseek/deepseek-v4.1-flash"
    assert load_settings().vision_model == "deepseek/deepseek-v4.1-flash"
    web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "vision_model": ""})
    assert load_settings().vision_model == ""  # One model for everything


def test_look_at_the_page_again_sends_one_page_and_changes_nothing_until_used(web, env, monkeypatch):
    from tests.test_studio_web import _finished

    import m2lab.eyes as ey
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings

    d = _finished(env, "job-look")
    (env / "inbox" / "paper.pdf").write_bytes(b"%PDF-1.4 test")
    url = "/api/studio/jobs/job-look/findings/A1/look"

    plan = web.get(url).get_json()
    assert plan["can"] is False and "eyes model" in plan["reason"]  # text-only model, no eyes yet
    assert web.post(url, headers=H).status_code == 409

    web.post("/api/studio/setup", headers=H, json={"provider": "openrouter", "vision_model": "deepseek/deepseek-v4.1-flash"})
    plan = web.get(url).get_json()
    assert plan["can"] and plan["page"] == 5 and plan["model"] == "deepseek/deepseek-v4.1-flash" and plan["passages"] == 1
    assert plan["est_usd"] < 0.01

    sent = {}
    monkeypatch.setattr(ey, "render_page", lambda pdf, page: sent.setdefault("page", (Path(pdf).name, page)) and b"jpeg")

    def fake_look(eyes, policy, jpeg, finding, passages, **kw):
        sent.update(model=eyes.model, passages=passages)
        return {"readings": {"F1:T78": "The population fell sharply"}, "holds": "no", "note": "The text was garbled by two columns."}

    monkeypatch.setattr(ey, "look_again", fake_look)
    assert web.post(url, json={}).status_code == 403  # CSRF header required
    r = web.post(url, headers=H)
    assert r.status_code == 200, r.get_json()
    assert sent == {"page": ("paper.pdf", 5), "model": "deepseek/deepseek-v4.1-flash", "passages": {"F1:T78": "Thexupsla iwn eth"}}
    saved = json.loads((d / "result.json").read_text())
    look = saved["findings"][0]["look"]
    assert look["readings"] == {"F1:T78": "The population fell sharply"} and look["page"] == 5 and look["holds"] == "no"
    assert "user_text" not in saved["files"][0]["evidence"][0]  # a suggestion only, until the person uses it
    titles = [e["title"] for e in Ledger(load_settings().ledger_db).events("job-look")]
    assert any("is looking at page 5" in t for t in titles) and any("the issue does not hold" in t for t in titles)

    # Use this text: the existing correction route keeps both versions
    r = web.post("/api/studio/jobs/job-look/evidence/F1:T78/text", headers=H, json={"text": look["readings"]["F1:T78"]})
    assert r.get_json()["user_text"] == "The population fell sharply"
    assert "The population fell sharply" in (d / "report.md").read_text()


def test_look_needs_a_cited_page(web, env):
    from tests.test_studio_web import _finished

    d = _finished(env, "job-nopage")
    result = json.loads((d / "result.json").read_text())
    result["findings"][0]["evidence"] = []
    (d / "result.json").write_text(json.dumps(result))
    plan = web.get("/api/studio/jobs/job-nopage/findings/A1/look").get_json()
    assert plan["can"] is False and "does not point at a page" in plan["reason"]
    assert web.get("/api/studio/jobs/job-nopage/findings/ZZ/look").status_code == 404


def test_projects_tab_and_settings_gear_are_in_the_menu(web):
    page = web.get("/studio").get_data(as_text=True)
    assert 'href="#/projects"' in page and 'class="gear"' in page
    assert 'class="nav mob" href="#/settings"' in page  # Settings stays in the menu on phones only
