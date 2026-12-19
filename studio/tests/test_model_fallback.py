"""Fallback models: tried in order when the main model does not answer; never past a policy stop."""
import asyncio
from types import SimpleNamespace

import pytest

from m2lab import policy as pol
from m2lab.llm import FallbackMiddleware, model_timeout_s


class Req(SimpleNamespace):
    def override(self, **kw):
        return Req(**{**self.__dict__, **kw})


def test_main_model_answer_skips_fallbacks():
    events = []
    mw = FallbackMiddleware([SimpleNamespace(model_name="cheap/b")], lambda *a: events.append(a), "main/a")
    assert mw.wrap_model_call(Req(model="main"), lambda r: "ok") == "ok"
    assert events == []


def test_timeout_moves_to_the_next_model_and_says_so():
    events, tried = [], []
    b, c = SimpleNamespace(model_name="cheap/b"), SimpleNamespace(model_name="cheap/c")

    def handler(r):
        tried.append(getattr(r.model, "model_name", r.model))
        if r.model is not c:
            raise TimeoutError("no answer")
        return "from c"

    mw = FallbackMiddleware([b, c], lambda *a: events.append(a), "main/a")
    assert mw.wrap_model_call(Req(model="main"), handler) == "from c"
    assert tried == ["main", "cheap/b", "cheap/c"]
    assert "main/a did not answer" in events[0][1] and "cheap/b" in events[0][1]


def test_all_models_fail_raises_the_last_error():
    mw = FallbackMiddleware([SimpleNamespace(model_name="cheap/b")])

    async def handler(r):
        raise TimeoutError(getattr(r.model, "model_name", "main"))

    with pytest.raises(TimeoutError, match="cheap/b"):
        asyncio.run(mw.awrap_model_call(Req(model="main"), handler))


def test_policy_stop_is_never_retried_on_another_model():
    tried = []

    def handler(r):
        tried.append(r.model)
        raise pol.PolicyViolation("blocked")

    mw = FallbackMiddleware([SimpleNamespace(model_name="cheap/b")])
    with pytest.raises(pol.PolicyViolation):
        mw.wrap_model_call(Req(model="main"), handler)
    assert tried == ["main"]


def test_timeout_setting(monkeypatch):
    monkeypatch.delenv("M2LAB_MODEL_TIMEOUT_S", raising=False)
    assert model_timeout_s() == 45.0
    monkeypatch.setenv("M2LAB_MODEL_TIMEOUT_S", "20")
    assert model_timeout_s() == 20.0
    monkeypatch.setenv("M2LAB_MODEL_TIMEOUT_S", "1")
    assert model_timeout_s() == 5.0
