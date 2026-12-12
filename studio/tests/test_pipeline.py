"""End-to-end pipeline tests: offline rules, HITL interrupt/resume, scripted agent."""

import json
import shutil

from langchain_core.messages import AIMessage

from m2lab.graph_store import GraphStore
from m2lab.ledger import Ledger
from m2lab.pipeline import Pipeline
from m2lab.settings import load_settings
from m2lab.watcher import Inbox

from .conftest import ScriptedModel


def _inbox(env, samples, hitl="auto", model=None):
    s = load_settings()
    s.hitl = hitl
    shutil.copytree(samples, s.inbox / "samples", dirs_exist_ok=True)
    pipe = Pipeline(s, model=model)
    return s, Inbox(s, lambda: pipe, ledger=pipe.ledger), pipe


def test_offline_package_cross_checks(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="off")
    job = inbox.submit(s.inbox / "samples" / "pump-assembly")
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "done"
    res = json.loads((s.outbox / job / "result.json").read_text())
    titles = [f["title"] for f in res["findings"]]
    assert any("Quantity mismatch for AC-1042" in t for t in titles)
    assert (s.outbox / job / "extraction.xlsx").exists()
    assert "Quantity mismatch" in (s.outbox / job / "report.md").read_text()
    # knowledge graph: assembly contains the bracket
    g = GraphStore(s.graph_db)
    used = g.where_used("AC-1042")
    assert any("AC-2000" in e["src"] for e in used)
    # knowledge base indexed through the indexer MCP server
    assert res["outputs"].get("kb_chunks", 0) > 0


def test_hitl_interrupt_edit_and_approve(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="auto")
    job = inbox.submit(s.inbox / "samples" / "AC-1042_mounting-bracket.pdf")
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "needs_review"
    assert "Critical issues were found" in row["review"]["reasons"]
    assert pipe.pending_review(job)["files"][0]["title_block"]["revision"] == "B"
    # the UI writes a decision; the worker picks it up and resumes the graph
    pipe.ledger.put_decision(job, {"action": "approve", "note": "rev C is correct",
                                   "edits": [{"file_id": "F1", "title_block": {"revision": "C"}}]})
    inbox.poll_decisions()
    inbox.work_once()
    assert pipe.ledger.get_job(job)["status"] == "done"
    res = json.loads((s.outbox / job / "result.json").read_text())
    assert res["files"][0]["title_block"]["revision"]["value"] == "C"
    assert res["files"][0]["title_block"]["revision"]["by"] == "human"


def test_hitl_reject_publishes_nothing(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="always")
    job = inbox.submit(s.inbox / "samples" / "AC-1050_drive-shaft.dxf")
    inbox.work_once()
    assert pipe.ledger.get_job(job)["status"] == "needs_review"
    pipe.resume(job, {"action": "reject"})
    assert pipe.ledger.get_job(job)["status"] == "rejected"
    assert GraphStore(s.graph_db).stats()["edges"] == 0


def test_resume_survives_restart(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="always")
    job = inbox.submit(s.inbox / "samples" / "AC-1050_drive-shaft.dxf")
    inbox.work_once()
    fresh = Pipeline(s)  # new process, same checkpoint database
    fresh.resume(job, {"action": "approve"})
    assert fresh.ledger.get_job(job)["status"] == "done"


def test_injection_file_is_flagged_and_held(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="auto")
    job = inbox.submit(s.inbox / "samples" / "supplier-note.txt")
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "needs_review"
    assert any("instruct an AI" in r for r in row["review"]["reasons"])


def test_duplicate_drop_is_not_reprocessed(env, samples):
    s, inbox, pipe = _inbox(env, samples, hitl="off")
    first = inbox.submit(s.inbox / "samples" / "supplier-note.txt")
    inbox.work_once()
    assert inbox.submit(s.inbox / "samples" / "supplier-note.txt") == first


def test_scripted_agent_classifies_reviews_and_cites(env, samples, monkeypatch):
    """A fake model drives the real Deep Agent: plan, classify, bad citation, good finding, finish."""
    script = [
        AIMessage("", tool_calls=[{"id": "1", "name": "write_todos", "args": {"todos": [
            {"content": "Classify AC-1042", "status": "in_progress"}, {"content": "Review", "status": "pending"}]}}]),
        AIMessage("", tool_calls=[{"id": "2", "name": "classify_file", "args": {
            "file_id": "F1", "doc_type": "engineering_drawing", "confidence": 0.97, "skill": "engineering-drawing",
            "rationale": "Title block, dimensions and revision table."}}]),
        AIMessage("", tool_calls=[{"id": "3", "name": "read_file", "args": {"file_path": "/skills/engineering-drawing/SKILL.md"}}]),
        AIMessage("", tool_calls=[{"id": "4", "name": "record_finding", "args": {
            "severity": "major", "category": "standards", "title": "Uncited claim", "detail": "x", "evidence_ids": ["F9:Z1"]}}]),
        AIMessage("", tool_calls=[{"id": "5", "name": "record_finding", "args": {
            "severity": "major", "category": "manufacturability", "title": "Galvanising after machining closes the H7 bore",
            "detail": "Note 3 requires hot dip galvanising after machining; the Ø40 H7 bore will be out of tolerance.",
            "evidence_ids": ["F1:N3", "F1:D4"], "recommendation": "Mask the bore or machine after galvanising."}}]),
        AIMessage("", tool_calls=[{"id": "6", "name": "link_entities", "args": {
            "subject_type": "drawing", "subject": "AC-1042", "relation": "requires_treatment", "object_type": "standard",
            "object": "ISO 1461", "evidence_ids": ["F1:N3"]}}]),
        AIMessage("", tool_calls=[{"id": "7", "name": "finish", "args": {
            "summary": "AC-1042 is a bracket drawing. Its revision is ambiguous and the galvanising note conflicts with the H7 bore."}}]),
        AIMessage("Done."),
    ]
    model = ScriptedModel.make(script)
    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test")
    s, inbox, pipe = _inbox(env, samples, hitl="off", model=model)
    job = inbox.submit(s.inbox / "samples" / "AC-1042_mounting-bracket.pdf")
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "done", row
    res = json.loads((s.outbox / job / "result.json").read_text())
    agent_findings = [f for f in res["findings"] if f["origin"] == "agent"]
    assert [f["title"] for f in agent_findings] == ["Galvanising after machining closes the H7 bore"]  # uncited one rejected
    assert res["summary"].startswith("AC-1042 is a bracket")
    assert res["files"][0]["classified_by"] == "agent"
    kinds = {e["kind"] for e in pipe.ledger.events(job)}
    assert {"plan", "classify", "skill", "finding", "step"} <= kinds
    assert any(e["rel"] == "requires_treatment" for e in GraphStore(s.graph_db).export()["edges"])


def test_agent_cannot_run_shell_commands(env, samples, monkeypatch, tmp_path):
    from pathlib import Path

    from m2lab.agent import JobContext, ToolDenyMiddleware, build_agent

    script = [
        AIMessage("", tool_calls=[{"id": "1", "name": "execute", "args": {"command": "cat /etc/passwd"}}]),
        AIMessage("", tool_calls=[{"id": "2", "name": "finish", "args": {"summary": "ok"}}]),
        AIMessage("Done."),
    ]
    seen_tools = []

    class Spy(ToolDenyMiddleware):
        def wrap_model_call(self, request, handler):
            seen_tools.append({getattr(t, "name", None) for t in request.tools})
            return handler(request)

    ctx = JobContext("j", [], [])
    agent = build_agent(ScriptedModel.make(script), ctx, [Spy(frozenset())], Path(tmp_path / "ws"))
    out = agent.invoke({"messages": [("user", "go")]})
    refused = [m for m in out["messages"] if getattr(m, "name", "") == "execute"]
    assert refused and "not available" in refused[0].content
    assert all("execute" not in names for names in seen_tools)
