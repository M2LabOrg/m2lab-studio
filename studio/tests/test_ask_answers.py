"""Ask always shows an answer: thinking models that return nothing get a retry, then a clear fallback."""

from __future__ import annotations

from langchain_core.messages import AIMessage

PASSAGE = {"file_name": "Significance.pdf", "file_path": "/in/Significance.pdf", "source_ref": "page 1",
           "excerpt": "Common guillemots died in large numbers; the article explains the statistics behind the cold case."}


class Fake:
    def __init__(self, replies, seen):
        self.replies, self.seen = replies, seen

    def invoke(self, msgs):
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def setup(env, monkeypatch, replies):
    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "x" * 40)
    monkeypatch.setenv("M2LAB_MODEL", "deepseek/deepseek-v4-pro")
    import m2lab.ask as ask
    import m2lab.llm as llm

    seen = []
    monkeypatch.setattr(ask, "_kb_passages", lambda q, s, k=6: [PASSAGE])

    def make(s, policy, max_tokens=None, reasoning=None):
        seen.append((max_tokens, reasoning))
        return Fake(replies, seen)

    monkeypatch.setattr(llm, "make_model", make)
    from m2lab.settings import load_settings

    return ask, load_settings(), seen


def test_empty_answer_is_retried_with_more_room(env, monkeypatch):
    empty = AIMessage(content="", response_metadata={"finish_reason": "length"})
    ask, s, seen = setup(env, monkeypatch, [empty, AIMessage(content="It is about a seabird die-off [1].")])
    r = ask.answer("what is the significance work about?", s)
    assert r["mode"] == "model" and r["answer"].startswith("It is about")
    assert [m for m, _ in seen] == [4000, 12000] and seen[0][1] == {"effort": "low"}


def test_still_empty_shows_passages_and_says_why(env, monkeypatch):
    empty = AIMessage(content="", response_metadata={"finish_reason": "length"})
    ask, s, _ = setup(env, monkeypatch, [empty, empty])
    r = ask.answer("what is the significance work about?", s)
    assert r["mode"] == "error" and "guillemots" in r["answer"]
    assert "spent its whole answer budget thinking" in r["note"]


def test_model_error_is_explained(env, monkeypatch):
    ask, s, _ = setup(env, monkeypatch, [RuntimeError("401 invalid key")])
    r = ask.answer("what is it about?", s)
    assert r["mode"] == "error" and "401 invalid key" in r["note"] and "guillemots" in r["answer"]


def test_reasoning_blocks_are_left_out():
    from m2lab.ask import message_text

    msg = AIMessage(content=[{"type": "reasoning", "reasoning": "hmm"}, {"type": "text", "text": "Answer."}])
    assert message_text(msg) == "Answer."
