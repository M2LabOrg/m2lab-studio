"""Model factory and the policy-gateway middleware for LangChain agents.

``make_model`` builds the chat model for the configured provider:

* OpenRouter  -> ``langchain_openrouter.ChatOpenRouter`` with the policy's
  provider routing (data_collection=deny, zdr, only/ignore)
* Ollama / any OpenAI-compatible server -> ``langchain_openai.ChatOpenAI``
  pointed at the local ``/v1`` endpoint

``GatewayMiddleware`` wraps every model call the agent and its subagents make:
policy check, redaction of outgoing messages, budget, audit line.
"""

from __future__ import annotations

from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from . import policy as pol
from .settings import PRODUCT_NAME, Settings


def make_model(settings: Settings, policy: dict, max_tokens: int | None = None, reasoning: dict | None = None):
    """``reasoning`` (OpenRouter only), e.g. {"effort": "low"}: thinking models spend output tokens
    on reasoning first, so a short budget can leave no room for the answer itself."""
    max_tokens = max_tokens or int(policy.get("limits", {}).get("max_output_tokens_per_call", 4096))
    if settings.provider == "openrouter":
        from langchain_openrouter import ChatOpenRouter

        extra = {"reasoning": reasoning} if reasoning else {}
        return ChatOpenRouter(
            **extra,
            model=settings.model,
            openrouter_api_key=settings.api_key,
            app_url="https://github.com/M2LabOrg/m2lab-studio",
            app_title=PRODUCT_NAME,
            openrouter_provider=pol.openrouter_provider_prefs(policy),
            max_tokens=max_tokens,
            temperature=0,
            max_retries=2,
        )
    from langchain_openai import ChatOpenAI

    base = settings.base_url.rstrip("/")
    if settings.provider == "ollama" and not base.endswith("/v1"):
        base += "/v1"
    return ChatOpenAI(model=settings.model, base_url=base, api_key=settings.api_key or "not-needed",
                      max_tokens=max_tokens, temperature=0, max_retries=1, timeout=600)


def _redact_content(content: Any, policy: dict, counts: dict[str, int]) -> Any:
    def add(c: dict[str, int]):
        for k, v in c.items():
            counts[k] = counts.get(k, 0) + v

    if isinstance(content, str):
        text, c = pol.redact_text(content, policy)
        add(c)
        return text
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text, c = pol.redact_text(block.get("text", ""), policy)
                add(c)
                block = {**block, "text": text}
            out.append(block)
        return out
    return content


def _measure(messages) -> tuple[int, int]:
    """Characters of text and number of images sent. Base64 image data is not counted as text."""
    chars = images = 0
    for m in messages:
        content = m.content
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") in {"image_url", "image"}:
                    images += 1
                elif isinstance(block, dict):
                    chars += len(str(block.get("text", "")))
                else:
                    chars += len(str(block))
        else:
            chars += len(str(content))
    return chars, images


class GatewayMiddleware(AgentMiddleware):
    """Every model call goes through the local policy first."""

    def __init__(self, settings: Settings, policy: dict, budget: pol.Budget, job_id: str = "",
                 rel_path: str | None = None, on_event: Callable[[str, str, dict], None] | None = None):
        super().__init__()
        self.settings, self.policy, self.budget = settings, policy, budget
        self.job_id, self.rel_path, self.on_event = job_id, rel_path, on_event

    def _prepare(self, request):
        decision = pol.decide(self.policy, self.settings.provider, self.settings.model, self.rel_path)
        if not decision.allowed:
            pol.audit({"job": self.job_id, "provider": self.settings.provider, "model": self.settings.model,
                       "blocked": True, "reason": decision.reason}, self.policy)
            raise pol.PolicyViolation(decision.reason)
        self.budget.before_call()
        counts: dict[str, int] = {}
        new_msgs = []
        for m in request.messages:
            if isinstance(m, (HumanMessage, ToolMessage)):
                m = m.model_copy(update={"content": _redact_content(m.content, self.policy, counts)})
            new_msgs.append(m)
        return request.override(messages=new_msgs), counts, _measure(new_msgs)

    def _after(self, response, counts, sent):
        chars, images = sent
        usage = {}
        msgs = getattr(response, "result", None) or []
        msg = msgs[-1] if msgs else (response if isinstance(response, AIMessage) else None)
        if msg is not None and getattr(msg, "usage_metadata", None):
            usage = dict(msg.usage_metadata)
        self.budget.after_call(usage.get("input_tokens", 0), usage.get("output_tokens", 0))
        entry = {"job": self.job_id, "provider": self.settings.provider, "model": self.settings.model,
                 "chars_sent": chars, "images_sent": images, "redactions": counts, "input_tokens": usage.get("input_tokens"),
                 "output_tokens": usage.get("output_tokens"), "blocked": False}
        pol.audit(entry, self.policy)
        if counts and self.on_event:
            self.on_event("gateway", f"Gateway redacted {sum(counts.values())} value(s) before sending", counts)

    def wrap_model_call(self, request, handler):
        request, counts, sent = self._prepare(request)
        response = handler(request)
        self._after(response, counts, sent)
        return response

    async def awrap_model_call(self, request, handler):
        request, counts, sent = self._prepare(request)
        response = await handler(request)
        self._after(response, counts, sent)
        return response
