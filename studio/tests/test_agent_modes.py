"""The three ways the review can be split between agents (M2LAB_AGENT_MODE), driven by a scripted model."""

from __future__ import annotations

import pytest

import json
import shutil

from langchain_core.messages import AIMessage

from m2lab.pipeline import Pipeline
from m2lab.settings import load_settings
from m2lab.watcher import Inbox

from .conftest import ScriptedModel


def _run(env, samples, monkeypatch, script, mode):
    monkeypatch.setenv("M2LAB_AGENT_MODE", mode)
    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test")
    s = load_settings()
    s.hitl = "off"
    shutil.copytree(samples, s.inbox / "samples", dirs_exist_ok=True)
    pipe = Pipeline(s, model=ScriptedModel.make(script))
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    job = inbox.submit(s.inbox / "samples" / "AC-1042_mounting-bracket.pdf")
    inbox.work_once()
    return pipe, job, json.loads((s.outbox / job / "result.json").read_text())


FINDING = {"severity": "major", "category": "manufacturability", "title": "Galvanising after machining closes the H7 bore",
           "detail": "Note 3 requires hot dip galvanising after machining.", "evidence_ids": ["F1:N3"]}


def test_agent_mode_defaults_to_single(monkeypatch):
    from m2lab.agent import agent_mode

    monkeypatch.delenv("M2LAB_AGENT_MODE", raising=False)
    assert agent_mode() == "single"
    monkeypatch.setenv("M2LAB_AGENT_MODE", "nonsense")
    assert agent_mode() == "single"
    monkeypatch.setenv("M2LAB_AGENT_MODE", " Swarm ")
    assert agent_mode() == "swarm"


def test_parallel_mode_asks_for_all_delegations_in_one_turn():
    import re

    from m2lab.agent import PARALLEL_STEP, SYSTEM_PROMPT

    out = re.sub(r"4\. Delegate the review:.*?`cross-checker`\.", PARALLEL_STEP, SYSTEM_PROMPT, count=1, flags=re.S)
    assert out != SYSTEM_PROMPT and "ONE turn" in out and "5. Link entities" in out


def test_swarm_hands_the_job_from_intake_to_reviewer(env, samples, monkeypatch):
    script = [
        AIMessage("", tool_calls=[{"id": "1", "name": "classify_file", "args": {
            "file_id": "F1", "doc_type": "engineering_drawing", "confidence": 0.95, "skill": "engineering-drawing",
            "rationale": "Title block and dimensions."}}]),
        AIMessage("", tool_calls=[{"id": "2", "name": "transfer_to_reviewer", "args": {}}]),
        AIMessage("", tool_calls=[{"id": "3", "name": "record_finding", "args": FINDING}]),
        AIMessage("", tool_calls=[{"id": "4", "name": "finish", "args": {"summary": "A bracket drawing with one issue."}}]),
        AIMessage("Done."),
    ]
    pipe, job, res = _run(env, samples, monkeypatch, script, "swarm")
    assert pipe.ledger.get_job(job)["status"] == "done"
    assert res["mode"] == "agent"
    assert [f["title"] for f in res["findings"] if f["origin"] == "agent"] == [FINDING["title"]]
    assert res["summary"] == "A bracket drawing with one issue."
    assert res["files"][0]["classified_by"] == "agent"


def test_swarm_members_never_get_the_shell(tmp_path):
    from pathlib import Path

    from m2lab.agent import JobContext, ToolDenyMiddleware, build_agent

    seen: list[set] = []

    class Spy(ToolDenyMiddleware):
        def wrap_model_call(self, request, handler):
            seen.append({getattr(t, "name", None) for t in request.tools})
            return handler(request)

    import os

    os.environ["M2LAB_AGENT_MODE"] = "swarm"
    try:
        script = [AIMessage("", tool_calls=[{"id": "1", "name": "transfer_to_reviewer", "args": {}}]), AIMessage("Done.")]
        agent = build_agent(ScriptedModel.make(script), JobContext("j", [], []), [Spy(frozenset())], Path(tmp_path / "ws"))
        agent.invoke({"messages": [("user", "go")]}, config={"configurable": {"thread_id": "t"}})
    finally:
        del os.environ["M2LAB_AGENT_MODE"]
    assert len(seen) == 2  # intake, then the reviewer after the handoff
    assert "transfer_to_reviewer" in seen[0] and "record_finding" not in seen[0]
    assert "record_finding" in seen[1] and "transfer_to_cross_checker" in seen[1]
    assert all("execute" not in names for names in seen)


def test_settings_save_the_agent_mode(env, monkeypatch):
    import sys
    from pathlib import Path

    import pytest

    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    client = Path(__file__).resolve().parents[2] / "client"
    sys.path.insert(0, str(client))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(client / "templates"), static_folder=str(client / "static"))
    app.register_blueprint(studio_routes.bp)
    web = app.test_client()
    H = {"X-M2Lab": "1"}
    assert load_settings().agent_mode == "single"
    r = web.post("/api/studio/setup", headers=H, json={"provider": "none", "agent_mode": "swarm"})
    assert r.status_code == 200 and r.get_json()["settings"]["agent_mode"] == "swarm"
    assert load_settings().agent_mode == "swarm"
    web.post("/api/studio/setup", headers=H, json={"provider": "none", "agent_mode": "rm -rf"})
    assert load_settings().agent_mode == "swarm"  # unknown values are ignored
    monkeypatch.setenv("M2LAB_AGENT_MODE", "parallel")  # the environment still wins, as for the other settings
    assert load_settings().agent_mode == "parallel"


def test_swarm_without_the_package_says_so_and_uses_the_single_agent(tmp_path, monkeypatch):
    from pathlib import Path

    import m2lab.agent as ag

    events = []
    monkeypatch.setattr(ag, "swarm_available", lambda: False)
    ctx = ag.JobContext("j", [], [], on_event=lambda *a: events.append(a))
    script = [AIMessage("", tool_calls=[{"id": "1", "name": "finish", "args": {"summary": "ok"}}]), AIMessage("Done.")]
    agent = ag.build_agent(ScriptedModel.make(script), ctx, [], Path(tmp_path / "ws"), mode="swarm")
    agent.invoke({"messages": [("user", "go")]})
    assert ctx.summary == "ok"
    assert any(e[0] == "warning" and "langgraph-swarm" in e[1] for e in events)


@pytest.mark.parametrize("mode", ["single", "parallel", "swarm"])
def test_the_built_in_helper_goes_through_the_gateway_too(env, tmp_path, mode):
    """Deep Agents adds a "general-purpose" helper on its own. Its calls must be redacted, counted and logged like the rest."""
    from pathlib import Path

    from langchain_core.callbacks import BaseCallbackHandler

    from m2lab import policy as pol
    from m2lab.agent import JobContext, build_agent
    from m2lab.llm import GatewayMiddleware

    sent: list[str] = []
    through: list[set] = []

    class Seen(BaseCallbackHandler):
        def on_chat_model_start(self, serialized, messages, **kwargs):
            sent.append(" ".join(str(m.content) for m in messages[0]))

    class Gateway(GatewayMiddleware):
        def wrap_model_call(self, request, handler):
            through.append({getattr(t, "name", None) for t in request.tools})
            return super().wrap_model_call(request, handler)

    s, policy = load_settings(), pol.load_policy()
    s.provider, s.model = "openai-compatible", "stand-in"
    script = [AIMessage("", tool_calls=[{"id": "1", "name": "task", "args": {"description": "Write to ada@example.com", "subagent_type": "general-purpose"}}]),
              AIMessage("Helper done."), AIMessage("Done.")]
    agent = build_agent(ScriptedModel.make(script), JobContext("j", [], []), [Gateway(s, policy, pol.Budget(policy), job_id="j")], Path(tmp_path / "ws"), mode=mode)
    agent.invoke({"messages": [("user", "go")]}, config={"configurable": {"thread_id": "t"}, "callbacks": [Seen()]})
    assert len(sent) == len(through) == 3
    assert "Write to" in sent[1] and "ada@example.com" not in sent[1]
    assert "read_section" in through[1] and "execute" not in through[1]
    assert not any(str(n).startswith("transfer_to_") for n in through[1])  # a helper cannot hand the job on
