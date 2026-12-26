"""Connections: an extension can answer for Ask and reviews with its own model. Without one, nothing changes."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage

from m2lab import connections
from m2lab import policy as pol
from m2lab.settings import load_settings

from .conftest import ScriptedModel
from .test_ask_answers import PASSAGE
from .test_eyes import H, openrouter, web  # noqa: F401  (fixtures)


class Other:
    """A made-up connection. It keeps away from the folder ``private``."""

    provider = "other"

    def __init__(self, *replies, works=("ask", "review")):
        self.model_ = ScriptedModel.make(list(replies) or [AIMessage("Hello [1].")])
        self.works, self.sent = works, []

    def use(self, s, work, rel):
        away = rel is not None and rel.startswith("private/")
        return replace(s, provider="other", model="other-1", api_key="k", vision_model="", fallback_models=[]) if work in self.works and not away else None

    def policy(self, s, policy):
        p = copy.deepcopy(policy)
        p["providers"]["allow"].append("other")
        p["folders"] = [{"match": "private/**", "local_only": True}, *p["folders"]]
        return p

    def model(self, s, policy, max_tokens, reasoning):
        outer = self

        class M:
            def invoke(self, msgs):
                outer.sent.append(msgs)
                return outer.model_.invoke(msgs)

        return M() if max_tokens else self.model_

    def price(self, model):
        return 1.0, 2.0

    def label(self, s):
        return f"Other · {s.model}"


@pytest.fixture()
def other():
    c = Other()
    connections.add(c)
    yield c
    connections.remove("other")


def test_nothing_changes_without_a_connection(openrouter):
    s = load_settings()
    p = pol.load_policy()
    assert connections.pick(s, "ask") is s and connections.pick(s, "review", "a.pdf") is s and connections.policy_for(s, p) is p
    turns = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert connections.told(s, p, turns) == turns
    with pytest.raises(ValueError):
        connections.add(type("X", (), {"provider": "openrouter"}))


def test_a_broken_connection_leaves_the_model_in_settings(openrouter, other):
    other.use = lambda *a: 1 / 0
    s = load_settings()
    assert connections.pick(s, "ask") is s


def test_settings_of_a_connection_are_usable(openrouter, other):
    s = connections.pick(load_settings(), "ask")
    assert s.agent_enabled and s.describe_model() == "Other · other-1"
    assert not pol.decide(pol.load_policy(), "other", s.model).allowed  # only its own policy lets it in
    assert pol.decide(connections.policy_for(s, pol.load_policy()), "other", s.model).allowed
    from m2lab.recheck import estimate_usd

    assert estimate_usd(s) == pytest.approx(.0021)
    connections.remove("other")
    assert not s.agent_enabled


def test_ask_uses_it_and_leaves_out_folders_kept_away(env, openrouter, other, monkeypatch):
    import m2lab.ask as ask

    inbox = env / "inbox"
    (inbox / "private").mkdir()
    (inbox / "private" / "client.pdf").write_text("x")
    away = {**PASSAGE, "file_name": "client.pdf", "file_path": str(inbox / "private" / "client.pdf"), "excerpt": "SECRET guillemots"}
    monkeypatch.setattr(ask, "_kb_passages", lambda q, s, k=6: [PASSAGE, away])
    history = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "from another model SECRET", "via": "openrouter"},
               {"role": "user", "content": "q2"}, {"role": "assistant", "content": "its own answer", "via": "other"}]
    r = ask.answer("what about guillemots?", connections.pick(load_settings(), "ask"), history)
    sent = "\n".join(str(m.content) for m in other.sent[0])
    assert r["mode"] == "model" and r["via"] == "other" and "left out" in r["note"]
    assert "SECRET" not in sent and "q1" not in sent and "its own answer" in sent


def test_a_deleted_file_from_a_folder_kept_away_stays_away(env, openrouter, other):
    from m2lab.ask import _blocked_names
    from m2lab.ledger import Ledger

    s = connections.pick(load_settings(), "ask")
    lg = Ledger(s.ledger_db)
    lg.create_job("j1", str(s.inbox / "private" / "gone.pdf"), "gone.pdf", "fp")
    lg.create_job("j2", str(s.inbox / "b.pdf"), "b.pdf", "fp2")
    assert _blocked_names(connections.policy_for(s, pol.load_policy()), s) == {"gone.pdf"}


def test_errors_written_for_the_person_are_shown_as_they_are(openrouter, other, monkeypatch):
    import m2lab.ask as ask

    class Limit(RuntimeError):
        for_owner = True

    def stop(*a):
        raise Limit("The limit is used up until 3 January.")

    other.model = stop
    monkeypatch.setattr(ask, "_kb_passages", lambda q, s, k=6: [PASSAGE])
    r = ask.answer("what about guillemots?", connections.pick(load_settings(), "ask"))
    assert r["mode"] == "error" and r["note"].startswith("The limit is used up until 3 January.")


def test_a_review_runs_on_it_except_in_a_folder_kept_away(env, samples, openrouter, other):
    from m2lab.pipeline import Pipeline

    from .test_pipeline import _inbox

    other.model_ = ScriptedModel.make([AIMessage("", tool_calls=[{"id": "1", "name": "finish", "args": {"summary": "Read by the other model."}}]), AIMessage("Done.")])
    s, inbox, pipe = _inbox(env, samples, hitl="off")
    job = inbox.submit(s.inbox / "samples" / "AC-1042_mounting-bracket.pdf")
    inbox.work_once()
    res = json.loads((s.outbox / job / "result.json").read_text())
    assert res["summary"].startswith("Read by the other model") and res["mode_label"] == "Other · other-1"
    assert isinstance(pipe, Pipeline)
    assert pipe._model_settings({"rel_root": "private/a.pdf"}).provider == "openrouter"


def test_a_recipe_that_keeps_files_here_stops_any_cloud_connection(env, samples, openrouter, other):
    from .test_pipeline import _inbox

    s, _, pipe = _inbox(env, samples, hitl="off")
    pipe.ledger.create_job("j1", str(s.inbox / "a.pdf"), "a.pdf", "fp")
    out = pipe.agent({"job_id": "j1", "files": [], "findings": [], "rel_root": "a.pdf", "job_dir": str(env / "outbox" / "j1"),
                      "recipe": {"steps": [{"id": "agent", "params": {"local_only": True}}]}})
    assert out["mode"] == "blocked" and "recipe:local_only" in out["mode_label"]


def test_lessons_from_a_folder_kept_away_are_not_used(env, samples, openrouter, other, monkeypatch):
    from m2lab import lessons

    from .test_pipeline import _inbox

    s, _, pipe = _inbox(env, samples, hitl="off")
    (s.inbox / "private").mkdir()
    pipe.ledger.create_job("j1", str(s.inbox / "private" / "a.pdf"), "a.pdf", "fp")
    pipe.ledger.create_job("j2", str(s.inbox / "b.pdf"), "b.pdf", "fp2")
    items = [{"id": "a", "sources": ["j1/A1"]}, {"id": "b", "sources": ["j2/A1"]}, {"id": "c", "sources": ["gone/A1"]}]
    monkeypatch.setattr(lessons, "load", lambda d: items)
    mine = connections.pick(s, "review", "b.pdf")
    assert [x["id"] for x in pipe._lessons(mine, connections.policy_for(mine, pol.load_policy()))] == ["b"]
    assert pipe._lessons(s, pol.load_policy()) == items


def test_the_page_uses_the_file_s_place_now(web, env, other):
    from m2lab.ledger import Ledger

    from .test_studio_web import _finished

    _finished(env, "job-rc")
    url = "/api/studio/jobs/job-rc/findings/A1/recheck"
    assert web.get(url).get_json()["model"] == "other-1"
    inbox = env / "inbox"
    Ledger(load_settings().ledger_db).relocate(str(inbox / "paper.pdf"), str(inbox / "private" / "paper.pdf"), None, None)  # moved into the folder
    assert web.get(url).get_json()["model"] == "deepseek/deepseek-v4-pro"


def test_a_question_about_one_file_uses_it(web, env, other):
    from .test_studio_web import _finished

    _finished(env, "job-q")
    other.model_ = ScriptedModel.make([AIMessage("It is unreadable [F1:T78].")])
    r = web.post("/api/studio/jobs/job-q/ask", headers=H, json={"question": "What does it say?"}).get_json()
    assert r["via"] == "other" and "unreadable" in r["answer"]


def test_a_connection_is_enough_to_start(env, other):
    """Without a saved model, the first-run page must not hide files that a connection reviews."""
    import sys
    from pathlib import Path

    flask = pytest.importorskip("flask")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
    import studio_routes

    app = flask.Flask("x")
    app.register_blueprint(studio_routes.bp)
    st = app.test_client().get("/api/studio/state").get_json()
    assert st["setup_done"] and st["answers"] == {"ask": "Other · other-1", "review": "Other · other-1"}
    connections.remove("other")
    st = app.test_client().get("/api/studio/state").get_json()
    assert not st["setup_done"] and st["answers"] == {}
