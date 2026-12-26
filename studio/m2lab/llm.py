"""Model factory and the policy-gateway middleware for LangChain agents.

``make_model`` builds the chat model for the configured provider:

* OpenRouter  -> ``langchain_openrouter.ChatOpenRouter`` with the policy's
  provider routing (data_collection=deny, zdr, only/ignore)
* Ollama / any OpenAI-compatible server -> ``langchain_openai.ChatOpenAI``
  pointed at the local ``/v1`` endpoint

``GatewayMiddleware`` wraps every model call the agent and its subagents make, and ``gated_invoke``
every one-off call (Ask, document chat, forecast plan and explanation, recipe drafts, connection test):
policy check, redaction of outgoing messages, budget, audit line.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware
from langgraph.errors import GraphBubbleUp
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from . import connections, local_models, policy as pol
from .settings import PRODUCT_NAME, Settings


def model_timeout_s() -> float:
    """Seconds to wait for one model reply before retrying (M2LAB_MODEL_TIMEOUT_S, default 45)."""
    import os

    try:
        return max(5.0, float(os.environ.get("M2LAB_MODEL_TIMEOUT_S", "45")))
    except ValueError:
        return 45.0


def make_model(settings: Settings, policy: dict, max_tokens: int | None = None, reasoning: dict | None = None):
    """``reasoning`` (OpenRouter and Ollama), e.g. {"effort": "low"}: thinking models spend output tokens
    on reasoning first, so a short budget can leave no room for the answer itself."""
    own = connections.get(settings.provider)
    if own:
        return own.model(settings, policy, max_tokens, reasoning)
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
            # Give up on a request that has not answered in time and try once more, instead of
            # waiting minutes for a provider that never replies. The SDK counts in milliseconds.
            request_timeout=int(model_timeout_s() * 1000),
            max_retries=1,
        )
    from langchain_openai import ChatOpenAI

    base = settings.base_url.rstrip("/")
    if settings.provider == "ollama" and not base.endswith("/v1"):
        base += "/v1"
    # Other OpenAI-compatible servers may refuse a setting they do not know, so only Ollama gets it
    extra = {"reasoning_effort": _ollama_effort(reasoning)} if reasoning and settings.provider == "ollama" else {}
    if settings.provider == "ollama" and local_models.on_this_computer(base):
        extra["callbacks"] = [_LocalUse(base, settings.model)]
    return ChatOpenAI(**extra, model=settings.model, base_url=base, api_key=settings.api_key or "not-needed",
                      max_tokens=max_tokens, temperature=0, max_retries=1, timeout=600)


class _LocalUse(BaseCallbackHandler):
    """Tells the idle watch when a local model is working, so its memory is given back afterwards."""

    def __init__(self, base: str, model: str):
        self.key = (base, model)

    def on_chat_model_start(self, *_a, **_k) -> None:
        local_models.idle.started(self.key)

    def on_llm_end(self, *_a, **_k) -> None:
        local_models.idle.ended(self.key)

    def on_llm_error(self, *_a, **_k) -> None:
        local_models.idle.ended(self.key)


def _ollama_effort(reasoning: dict) -> str:
    """Many local models can only think fully or not at all, and Ollama reads "low" as fully, which takes
    minutes on a laptop. So a call that asks for little thinking gets none. Models that cannot switch it
    off (GPT-OSS) use their lowest level, and models that never think ignore it."""
    effort = str(reasoning.get("effort") or "")
    return "none" if reasoning.get("enabled") is False or effort in {"", "none", "minimal", "low"} else effort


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

    def _model_id(self, request) -> str:
        """The model this call goes to: the main model, or a fallback model the user chose."""
        m = getattr(request, "model", None)
        return getattr(m, "model_name", None) or getattr(m, "model", None) or self.settings.model

    def _prepare(self, request):
        mid = self._model_id(request)
        decision = pol.decide(self.policy, self.settings.provider, mid, self.rel_path, self.settings.base_url)
        if not decision.allowed:
            pol.audit({"job": self.job_id, "provider": self.settings.provider, "model": mid,
                       "blocked": True, "reason": decision.reason}, self.policy)
            raise pol.PolicyViolation(decision.reason)
        _check_cap(self.settings, self.policy, {"job": self.job_id, "provider": self.settings.provider, "model": mid})
        self.budget.before_call()
        counts: dict[str, int] = {}
        new_msgs = []
        for m in request.messages:
            if isinstance(m, (HumanMessage, ToolMessage)):
                m = m.model_copy(update={"content": _redact_content(m.content, self.policy, counts)})
            new_msgs.append(m)
        return request.override(messages=new_msgs), counts, (*_measure(new_msgs), mid)

    def _after(self, response, counts, sent, t0: float | None = None):
        chars, images, mid = sent
        usage = {}
        msgs = getattr(response, "result", None) or []
        msg = msgs[-1] if msgs else (response if isinstance(response, AIMessage) else None)
        if msg is not None and getattr(msg, "usage_metadata", None):
            usage = dict(msg.usage_metadata)
        self.budget.after_call(usage.get("input_tokens", 0), usage.get("output_tokens", 0))
        entry = {"job": self.job_id, "provider": self.settings.provider, "model": mid,
                 "chars_sent": chars, "images_sent": images, "redactions": counts, "input_tokens": usage.get("input_tokens"),
                 "output_tokens": usage.get("output_tokens"), **_cost_fields(msg, self.settings, usage, mid), "blocked": False}
        if t0 is not None:  # how long the model took to answer, for speed checks (no content)
            entry["seconds"] = round(time.monotonic() - t0, 2)
        pol.audit(entry, self.policy)
        if counts and self.on_event:
            self.on_event("gateway", f"Gateway redacted {sum(counts.values())} value(s) before sending", counts)

    def wrap_model_call(self, request, handler):
        request, counts, sent = self._prepare(request)
        t0 = time.monotonic()
        response = handler(request)
        self._after(response, counts, sent, t0)
        return response

    async def awrap_model_call(self, request, handler):
        request, counts, sent = self._prepare(request)
        t0 = time.monotonic()
        response = await handler(request)
        self._after(response, counts, sent, t0)
        return response


def _cost_fields(msg, settings: Settings, usage: dict, model: str | None = None) -> dict:
    """``cost_usd`` and ``cost_source`` for the audit line (see ``spend.call_cost``); empty when unknown."""
    from . import spend

    try:
        cost, source = spend.call_cost(msg, settings.provider, model or settings.model, usage, settings.outbox)
    except Exception:
        return {}
    return {} if cost is None else {"cost_usd": cost, "cost_source": source}


def _check_cap(settings: Settings, policy: dict, base: dict) -> None:
    """Stop a cloud call once Studio's own count reached the monthly cap (Settings > Spending)."""
    from . import spend

    if not policy.get("limits", {}).get("monthly_budget_usd"):
        return
    reason = spend.cap_reached(settings, policy, pol.audit_path())
    if reason:
        pol.audit({**base, "blocked": True, "reason": "monthly cap reached"}, policy)
        raise pol.PolicyViolation(reason)


def gated_invoke(settings: Settings, policy: dict, messages, *, purpose: str, job_id: str = "",
                 rel_path: str | None = None, budget: pol.Budget | None = None, max_tokens: int | None = None,
                 reasoning: dict | None = None, schema=None):
    """One model call outside the agent, through the same gateway as ``GatewayMiddleware``.

    Policy check (a blocked call is audited and raises ``PolicyViolation``), budget, redaction of every
    message except the system prompt, and one audit line for the call, also when it fails. With ``schema``
    (a pydantic model) the parsed object is returned, otherwise the model's message.
    """
    base = {"job": job_id, "purpose": purpose, "provider": settings.provider, "model": settings.model}
    decision = pol.decide(policy, settings.provider, settings.model, rel_path, settings.base_url)
    if not decision.allowed:
        pol.audit({**base, "blocked": True, "reason": decision.reason}, policy)
        raise pol.PolicyViolation(decision.reason)
    _check_cap(settings, policy, base)
    budget = budget or pol.Budget(policy)
    budget.before_call()
    if isinstance(messages, str):
        messages = [HumanMessage(messages)]
    counts: dict[str, int] = {}
    msgs = [m if isinstance(m, SystemMessage) else m.model_copy(update={"content": _redact_content(m.content, policy, counts)})
            for m in messages]
    chars, images = _measure(msgs)
    model = make_model(settings, policy, max_tokens=max_tokens, reasoning=reasoning)
    if schema is not None:
        model = model.with_structured_output(schema, include_raw=True)
    try:
        out = model.invoke(msgs)
    except Exception as exc:
        pol.audit({**base, "chars_sent": chars, "error": type(exc).__name__}, policy)
        raise
    raw = out.get("raw") if schema is not None else out
    usage = dict(getattr(raw, "usage_metadata", None) or {})
    budget.after_call(usage.get("input_tokens", 0) or 0, usage.get("output_tokens", 0) or 0)
    pol.audit({**base, "chars_sent": chars, "images_sent": images, "redactions": counts,
               "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
               **_cost_fields(raw, settings, usage), "blocked": False},
              policy)
    if schema is None:
        return out
    if out.get("parsed") is None:
        raise ValueError(f"The model's answer did not match the expected form: {out.get('parsing_error')}")
    return out["parsed"]


# ── fallback models: tried in order when the main model does not answer ─────

def make_fallback_models(settings: Settings, policy: dict) -> list:
    """The user's fallback models (Settings), each built like the main model. Ones the policy blocks are left out."""
    out = []
    for mid in settings.fallback_models:
        if pol.decide(policy, settings.provider, mid, base_url=settings.base_url).allowed:
            out.append(make_model(replace(settings, model=mid), policy))
    return out


class FallbackMiddleware(AgentMiddleware):
    """When the main model fails or does not answer in time, try the user's fallback models in order.

    Each attempt still goes through the GatewayMiddleware inside it, so the policy, budget, spending cap,
    redaction and audit apply to fallback models too. A policy stop is never retried on another model.
    """

    def __init__(self, models: list, on_event: Callable[[str, str, dict], None] | None = None, main: str = ""):
        super().__init__()
        self.models, self.on_event, self.main = models, on_event, main

    def _note(self, exc: Exception, model) -> None:
        if self.on_event:
            name = getattr(model, "model_name", None) or getattr(model, "model", "") or "the fallback model"
            self.on_event("warning", f"{self.main or 'The main model'} did not answer ({type(exc).__name__}). Trying {name}.",
                          {"error": str(exc)[:300], "fallback": name})

    def wrap_model_call(self, request, handler):
        try:
            return handler(request)
        except (pol.PolicyViolation, GraphBubbleUp):
            raise
        except Exception as exc:
            last = exc
        for m in self.models:
            self._note(last, m)
            try:
                return handler(request.override(model=m))
            except (pol.PolicyViolation, GraphBubbleUp):
                raise
            except Exception as exc:
                last = exc
        raise last

    async def awrap_model_call(self, request, handler):
        try:
            return await handler(request)
        except (pol.PolicyViolation, GraphBubbleUp):
            raise
        except Exception as exc:
            last = exc
        for m in self.models:
            self._note(last, m)
            try:
                return await handler(request.override(model=m))
            except (pol.PolicyViolation, GraphBubbleUp):
                raise
            except Exception as exc:
                last = exc
        raise last
