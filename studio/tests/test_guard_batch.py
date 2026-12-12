"""The guard node redacts all files on one guardrail session and falls back per file."""

from types import SimpleNamespace

from m2lab import mcp_bridge
from m2lab.pipeline import Pipeline


class _Ledger:
    def __init__(self):
        self.events = []

    def event(self, job_id, kind, msg, data=None):
        self.events.append((kind, msg))


def _fake(ledger):
    return SimpleNamespace(ledger=ledger, s=object(), _guardrail_redact=None)


def test_batch_uses_one_session(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_bridge, "call_many", lambda name, cs, s: calls.append(cs) or [f"ok{i}" for i in range(len(cs))])
    monkeypatch.setattr(mcp_bridge, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no per-file call")))
    ledger = _Ledger()
    out = Pipeline._guardrail_redact(_fake(ledger), "j", [{"text": "a"}, {"text": "b"}])
    assert out == ["ok0", "ok1"]
    assert len(calls) == 1 and len(calls[0]) == 2
    assert ledger.events == []


def test_batch_failure_falls_back_per_file(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("server died")

    def one(name, tool, args, s):
        if args["text"] == "bad":
            raise RuntimeError("nope")
        return "redacted " + args["text"]

    monkeypatch.setattr(mcp_bridge, "call_many", boom)
    monkeypatch.setattr(mcp_bridge, "call", one)
    ledger = _Ledger()
    out = Pipeline._guardrail_redact(_fake(ledger), "j", [{"text": "good"}, {"text": "bad"}])
    assert out == ["redacted good", None]  # None -> local patterns for that file only
    kinds = [k for k, _ in ledger.events]
    assert kinds == ["warning", "warning"]
