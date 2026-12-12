"""Stopping a run: queued jobs stop at once, running ones at their next step."""

from __future__ import annotations

import pytest

from m2lab.ledger import JobCancelled, Ledger


def test_queued_job_is_cancelled_and_can_be_dropped_again(tmp_path):
    lg = Ledger(tmp_path / "l.db")
    lg.create_job("j1", "/in/a.pdf", "a.pdf", "fp1")
    assert lg.request_stop("j1") == "cancelled"
    assert lg.get_job("j1")["status_text"].startswith("Stopped by you")
    assert lg.seen_fingerprint("fp1") is None  # dropping it again processes it again
    assert lg.request_stop("j1") is None  # already final


def test_running_job_stops_at_next_step(tmp_path):
    lg = Ledger(tmp_path / "l.db")
    lg.create_job("j2", "/in/b.pdf", "b.pdf", "fp2")
    lg.watch("j2")
    lg.set_status("j2", "extracting")
    assert lg.request_stop("j2") == "stopping"
    with pytest.raises(JobCancelled):
        lg.event("j2", "tool", "Reading page 2")
    with pytest.raises(JobCancelled):
        lg.set_status("j2", "thinking")
    lg.set_status("j2", "cancelled")  # final statuses always go through
    assert lg.get_job("j2")["status"] == "cancelled"


def test_unwatched_writers_are_not_interrupted(tmp_path):
    lg = Ledger(tmp_path / "l.db")
    lg.create_job("j3", "/in/c.pdf", "c.pdf", "fp3")
    lg.set_status("j3", "thinking")
    lg.request_stop("j3")
    lg.event("j3", "note", "the web side may still log")  # no exception


def test_pipeline_marks_stopped_job_cancelled(env, samples, monkeypatch):
    from m2lab.ledger import Ledger
    from m2lab.pipeline import Pipeline
    from m2lab.settings import load_settings

    s = load_settings()
    lg = Ledger(s.ledger_db)
    pipe = Pipeline(s, ledger=lg)
    lg.create_job("j4", str(samples), "x", "fp4")

    class Boom:
        def invoke(self, payload, config=None):
            lg.request_stop("j4")
            lg.event("j4", "tool", "next step")
            raise AssertionError("not reached")

    monkeypatch.setattr(pipe, "graph_for", lambda recipe: Boom())
    lg.set_status("j4", "extracting")
    assert pipe._invoke("j4", {}, {})["status"] == "cancelled"
    assert lg.get_job("j4")["status"] == "cancelled"


def test_stop_route(env, monkeypatch):
    import sys
    from pathlib import Path

    flask = pytest.importorskip("flask")
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
    import studio_routes
    from m2lab.settings import load_settings

    app = flask.Flask(__name__)
    app.register_blueprint(studio_routes.bp)
    web = app.test_client()
    lg = Ledger(load_settings().ledger_db)
    lg.create_job("j5", "/in/d.pdf", "d.pdf", "fp5")
    H = {"X-M2Lab": "1"}
    assert web.post("/api/studio/jobs/j5/stop").status_code == 403  # CSRF header required
    assert web.post("/api/studio/jobs/j5/stop", headers=H).get_json() == {"ok": True, "status": "cancelled"}
    assert web.post("/api/studio/jobs/j5/stop", headers=H).status_code == 409


def test_publishing_job_cannot_be_stopped_half_way(tmp_path):
    """Stop during publishing left expense rows and search passages behind while saying nothing was published."""
    lg = Ledger(tmp_path / "l.db")
    lg.create_job("j9", "/in/r.jpg", "r.jpg", "fp9")
    lg.set_status("j9", "publishing")
    assert lg.request_stop("j9") is None
    assert lg.get_job("j9")["status"] == "publishing"
