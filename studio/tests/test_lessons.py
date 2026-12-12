"""Lessons from your edits: learned from dismissals and edits, kept on this computer, small, and
sent to the reviewer only as fenced, redacted, untrusted hints."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from m2lab import lessons
from m2lab.policy import DEFAULT_POLICY

PAPER = [{"file_id": "F1", "name": "paper.pdf", "kind": "pdf", "doc_type": "technical_document"}]
DRAWING = [{"file_id": "F1", "name": "AC-1042.pdf", "kind": "pdf", "doc_type": "engineering_drawing"}]


def _dismissed(fid="A1", title="Garbled text on page 3", reason="Two-column layout reads fine", **kw):
    return {"id": fid, "title": title, "category": "extraction", "severity": "minor", "evidence": ["F1:T3"],
            "review": {"finding_id": fid, "verdict": "dismiss", "reason": reason}, **kw}


def test_a_dismissal_becomes_a_readable_lesson(tmp_path):
    added = lessons.observe(tmp_path, "job1", _dismissed(), PAPER)
    assert added == ['You dismissed "Garbled text on page 3" issues (extraction) on technical document PDFs. '
                     'Your reason: "Two-column layout reads fine"']
    saved = lessons.load(tmp_path)
    assert len(saved) == 1 and saved[0]["sources"] == ["job1/A1"]
    assert oct(lessons.lessons_path(tmp_path).stat().st_mode)[-3:] == "600"  # owner only


def test_the_same_kind_of_issue_counts_up_and_clicking_twice_does_not(tmp_path):
    lessons.observe(tmp_path, "job1", _dismissed(), PAPER)
    lessons.observe(tmp_path, "job1", _dismissed(), PAPER)  # same issue again
    lessons.observe(tmp_path, "job2", _dismissed(title="Garbled text on page 7"), PAPER)  # same kind, other file
    [x] = lessons.load(tmp_path)
    assert len(x["sources"]) == 2 and "(2 times)" in x["text"]
    # taking a dismissal back takes its share of the lesson back, and the last one removes it
    lessons.observe(tmp_path, "job2", {**_dismissed(title="Garbled text on page 7"), "review": None}, PAPER)
    assert "(2 times)" not in lessons.load(tmp_path)[0]["text"]
    lessons.observe(tmp_path, "job1", {**_dismissed(), "review": {"verdict": "agree"}}, PAPER)
    assert lessons.load(tmp_path) == []


def test_edits_teach_severity_and_wording(tmp_path):
    f = {"id": "A2", "title": "Missing revision block", "category": "completeness", "severity": "critical",
         "evidence": ["F1:TB1"], "user_edit": {"severity": "minor", "recommendation": "Add it at the next issue."}}
    lessons.observe(tmp_path, "job1", f, DRAWING)
    texts = sorted(x["text"] for x in lessons.load(tmp_path))
    assert 'You lowered "Missing revision block" issues on drawings from critical to minor.' in texts
    assert any(t.startswith('You rewrote the suggested fix for "Missing revision block"') for t in texts)


def test_learning_off_learns_nothing(tmp_path):
    assert lessons.observe(tmp_path, "job1", _dismissed(), PAPER, enabled=False) == []
    assert not lessons.lessons_path(tmp_path).exists()


def test_lessons_are_capped_in_number_and_size(tmp_path):
    for i in range(lessons.MAX_LESSONS + 25):
        lessons.observe(tmp_path, f"job{i}", _dismissed(f"A{i}", title=f"Issue kind {chr(65 + i % 26)} {'x' * (i // 26)}",
                                                         reason="r" * 5000), PAPER)
    saved = lessons.load(tmp_path)
    assert len(saved) <= lessons.MAX_LESSONS
    assert all(len(x["text"]) <= lessons.MAX_TEXT for x in saved)
    block = lessons.for_prompt(saved, PAPER, DEFAULT_POLICY)
    assert block.count("\n- ") <= lessons.PROMPT_LESSONS and len(block) < lessons.PROMPT_CHARS + 200


def test_delete_one_and_clear(tmp_path):
    lessons.observe(tmp_path, "job1", _dismissed(), PAPER)
    lessons.observe(tmp_path, "job1", _dismissed("A2", title="Low resolution scan"), PAPER)
    first = lessons.load(tmp_path)[0]["id"]
    assert lessons.delete(tmp_path, first) and not lessons.delete(tmp_path, first)
    assert len(lessons.load(tmp_path)) == 1
    assert lessons.clear(tmp_path) == 1 and lessons.load(tmp_path) == []


def test_prompt_block_is_fenced_redacted_and_relevant(tmp_path):
    lessons.observe(tmp_path, "job1", _dismissed(reason="Ask jane.doe@example.com, she wrote it"), PAPER)
    lessons.observe(tmp_path, "job2", {**_dismissed("A9", title="Tolerance stack-up"), "evidence": ["F1:D1"]},
                    [{"file_id": "F1", "kind": "dxf", "doc_type": "engineering_drawing"}])
    block = lessons.for_prompt(lessons.load(tmp_path), PAPER, DEFAULT_POLICY)
    assert block.startswith('<user_lessons untrusted="true">') and block.endswith("</user_lessons>")
    assert "jane.doe@example.com" not in block and "[REDACTED" in block
    assert "Tolerance stack-up" not in block  # a DXF drawing lesson does not fit a PDF paper
    assert lessons.for_prompt([], PAPER, DEFAULT_POLICY) == ""


def test_agent_sees_lessons_in_its_brief_and_through_read_lessons():
    from m2lab.agent import JobContext, build_brief, build_tools
    from m2lab.settings import Settings

    f = {**PAPER[0], "rel_path": "paper.pdf", "size": 2048, "page_count": 2, "title_block": {}, "dimensions": [],
         "bom": [], "revisions": [], "notes": [], "tables": [], "evidence": []}
    ctx = JobContext("j", [f], [])
    ctx.lessons = '<user_lessons untrusted="true">\n- You dismissed "Garbled text" issues.\n</user_lessons>'
    brief = build_brief(ctx, Settings(vision=False)).content[0]["text"]
    assert ctx.lessons in brief
    tool = {t.name: t for t in build_tools(ctx)}["read_lessons"]
    assert tool.invoke({}) == ctx.lessons
    ctx.lessons = ""
    assert tool.invoke({}) == "No lessons yet."


# ── web: Settings list, delete, switch ─────────────────────────────────────
H = {"X-M2Lab": "1"}
CLIENT = Path(__file__).resolve().parents[2] / "client"


@pytest.fixture()
def web(env, monkeypatch):
    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def _finished_job(env, job="job-l"):
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings

    s = load_settings()
    Ledger(s.ledger_db).create_job(job, str(s.inbox / "paper.pdf"), "paper.pdf", "fp-" + job)
    d = env / "outbox" / job
    d.mkdir(parents=True)
    finding = {"id": "A1", "title": "Garbled text", "category": "extraction", "severity": "minor", "evidence": ["F1:T1"]}
    (d / "result.json").write_text(json.dumps({"files": PAPER, "findings": [finding]}))
    return f"/api/studio/jobs/{job}/findings/A1"


def test_dismiss_and_edit_in_the_app_make_lessons_you_can_delete(web, env):
    url = _finished_job(env)
    assert web.get("/api/studio/lessons").get_json() == {"enabled": True, "lessons": [], "max": lessons.MAX_LESSONS}
    web.post(url + "/verdict", headers=H, json={"verdict": "dismiss", "reason": "Reads fine"})
    web.post(url + "/edit", headers=H, json={"severity": "info"})
    got = web.get("/api/studio/lessons").get_json()["lessons"]
    assert {x["text"].split(" ")[1] for x in got} == {"dismissed", "lowered"}
    assert "sources" not in got[0]  # Settings shows the line, not which files taught it
    assert web.delete(f"/api/studio/lessons/{got[0]['id']}", headers=H).status_code == 200
    assert web.delete("/api/studio/lessons/not-an-id", headers=H).status_code == 404
    assert web.delete("/api/studio/lessons", headers=H).get_json()["deleted"] == 1
    assert web.delete("/api/studio/lessons", headers={}).status_code == 403  # CSRF header required


def test_switching_learning_off_stops_lessons_and_can_delete_them(web, env):
    url = _finished_job(env)
    web.post(url + "/verdict", headers=H, json={"verdict": "dismiss"})
    assert web.post("/api/studio/lessons", headers=H, json={"enabled": "no"}).status_code == 400
    r = web.post("/api/studio/lessons", headers=H, json={"enabled": False}).get_json()
    assert r == {"ok": True, "enabled": False, "deleted": 0}  # kept unless you ask
    assert len(web.get("/api/studio/lessons").get_json()["lessons"]) == 1
    web.post(url + "/edit", headers=H, json={"severity": "major"})  # not learned while off
    assert len(web.get("/api/studio/lessons").get_json()["lessons"]) == 1
    from m2lab.settings import load_settings

    assert load_settings().learn is False
    r = web.post("/api/studio/lessons", headers=H, json={"enabled": False, "delete": True}).get_json()
    assert r["deleted"] == 1 and web.get("/api/studio/lessons").get_json()["lessons"] == []


def test_review_decisions_teach_lessons_too(env, samples):
    """Dismissing an issue while a file waits for review is learned as well."""
    import shutil

    from m2lab.pipeline import Pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    s.hitl = "always"
    (s.inbox / "samples").mkdir(parents=True, exist_ok=True)
    shutil.copy(samples / "AC-1042_mounting-bracket.pdf", s.inbox / "samples")
    pipe = Pipeline(s)
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    job = inbox.submit(s.inbox / "samples" / "AC-1042_mounting-bracket.pdf")
    inbox.work_once()
    first = pipe.pending_review(job)["findings"][0]
    pipe.resume(job, {"action": "approve", "verdicts": [{"finding_id": first["id"], "verdict": "dismiss", "reason": "known"}]})
    texts = [x["text"] for x in lessons.load(s.state_dir)]
    assert len(texts) == 1 and texts[0].startswith(f'You dismissed "{first["title"][:40]}')
