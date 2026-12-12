"""The classic chat's LLM calls pass the same policy gateway as the agent."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))


@pytest.fixture()
def gw(env):
    import llm_gateway

    return llm_gateway


def _capture():
    seen = {}

    def send(provider, model, messages, tools, extra):
        seen.update(provider=provider, model=model, messages=messages, extra=extra)
        return {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}

    return seen, send


def test_redacts_and_audits(gw, env):
    from m2lab import policy as pol

    seen, send = _capture()
    msgs = [{"role": "system", "content": "Context: contact jane.doe@example.com"},
            {"role": "user", "content": "My key is sk-or-v1-" + "b" * 48 + " call +44 20 7946 0958"}]
    out = gw.guarded_call({"id": "openrouter", "type": "openrouter"}, "anthropic/claude-sonnet-4.5", msgs, None, send)
    assert out["choices"][0]["message"]["content"] == "ok"
    sent = " ".join(m["content"] for m in seen["messages"])
    assert "jane.doe@example.com" not in sent and "b" * 48 not in sent
    assert seen["extra"]["provider"].get("zdr") is True and seen["extra"]["provider"]["data_collection"] == "deny"
    log = pol.read_audit()
    assert log[0]["purpose"] == "chat" and log[0]["redactions"] and log[0]["input_tokens"] == 12
    assert "jane" not in str(log)


def test_blocks_by_policy(gw, env):
    from m2lab import policy as pol

    p = pol.load_policy()
    p["mode"] = "local-only"
    pol.save_policy(p)
    seen, send = _capture()
    out = gw.guarded_call({"id": "openrouter", "type": "openrouter"}, "x/y", [{"role": "user", "content": "hi"}], None, send)
    assert not seen and "not sent" in out["choices"][0]["message"]["content"]
    # local models are still fine
    gw.guarded_call({"id": "ollama", "type": "ollama"}, "qwen3:8b", [{"role": "user", "content": "hi"}], None, send)
    assert seen["model"] == "qwen3:8b"


def test_free_models_blocked_by_default(gw, env):
    seen, send = _capture()
    out = gw.guarded_call({"id": "openrouter", "type": "openrouter"}, "meta/llama:free",
                          [{"role": "user", "content": "hi"}], None, send)
    assert not seen and "not sent" in out["choices"][0]["message"]["content"]


def test_keys_are_masked_and_kept(gw):
    saved = {"llm_providers": [{"id": "github_copilot", "api_key": "ghp_" + "x" * 36}]}
    shown = gw.mask_provider_keys({"llm_providers": [dict(saved["llm_providers"][0])]})
    masked = shown["llm_providers"][0]["api_key"]
    assert "x" * 10 not in masked and gw.is_masked(masked)
    back = gw.keep_saved_keys({"llm_providers": [{"id": "github_copilot", "api_key": masked}]}, saved)
    assert back["llm_providers"][0]["api_key"] == saved["llm_providers"][0]["api_key"]


def test_audit_counts_images_apart_from_text():
    """Base64 page images were counted as millions of "chars sent"."""
    from langchain_core.messages import HumanMessage

    from m2lab.llm import _measure

    msg = HumanMessage(content=[{"type": "text", "text": "hello"},
                                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 100000}}])
    assert _measure([msg, HumanMessage(content="abc")]) == (8, 1)


def test_page_images_are_shrunk_before_sending(tmp_path):
    from PIL import Image

    from m2lab.agent import IMAGE_MAX_SIDE, _image_for_model

    png = tmp_path / "F1-p1.png"
    Image.effect_noise((2400, 1800), 64).convert("RGB").save(png)
    mime, data = _image_for_model(png)
    assert mime == "image/jpeg" and len(data) < png.stat().st_size / 3
    import io

    assert max(Image.open(io.BytesIO(data)).size) <= IMAGE_MAX_SIDE
