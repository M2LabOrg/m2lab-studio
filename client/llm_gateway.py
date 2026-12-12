"""Policy gateway for the classic chat.

Every LLM call the classic chat makes goes through :func:`guarded_call`, the
same local policy the M2Lab Studio agent uses (``m2lab-policy.yaml``):

* allowed / blocked providers and models, local-only and offline modes
* personal data and secrets are redacted before a message leaves the machine
* one audit line per call (where it went, sizes, what was hidden; no content)
* OpenRouter calls carry the policy's provider preferences (zero data
  retention, no data collection)

If the agent runtime is not importable the chat keeps working as before, and
a warning is logged once.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "studio"))

try:
    from m2lab import policy as pol
    from m2lab.settings import PRODUCT_NAME, load_settings, mask_secret
except Exception as exc:  # pragma: no cover - only without the studio folder
    pol = None
    log.warning("Policy gateway unavailable, chat calls are not filtered: %s", exc)

OPENROUTER_URL = "https://openrouter.ai/api/v1"
MASK_MARKERS = ("…", "••••")

# classic provider id/type → policy provider name
def provider_kind(provider: dict) -> str:
    if provider.get("type") == "ollama":
        return "ollama"
    if provider.get("type") == "openrouter" or provider.get("id") == "openrouter":
        return "openrouter"
    if provider.get("type") == "copilot":
        return "copilot"
    if provider.get("id") == "azure_foundry":
        return "azure_foundry"
    return "openai-compatible"


def openrouter_key(provider: dict) -> str:
    if provider.get("api_key") and not is_masked(provider["api_key"]):
        return provider["api_key"]
    if pol is not None:
        s = load_settings()
        if s.provider == "openrouter" and s.api_key:
            return s.api_key
    return os.environ.get("OPENROUTER_API_KEY", "")


def openrouter_models() -> list[str]:
    if pol is None:
        return []
    s = load_settings()
    models = [s.model] if s.provider == "openrouter" and s.model else []
    for m in ("anthropic/claude-sonnet-4.5", "openai/gpt-5-mini", "google/gemini-2.5-flash"):
        if m not in models:
            models.append(m)
    return models


def is_masked(value: str | None) -> bool:
    return bool(value) and any(m in str(value) for m in MASK_MARKERS)


def mask_provider_keys(config: dict) -> dict:
    """Never send API keys to the browser."""
    for p in config.get("llm_providers", []):
        if p.get("api_key"):
            p["api_key"] = mask_secret(p["api_key"]) if pol is not None else "••••"
    return config


def keep_saved_keys(incoming: dict, saved: dict) -> dict:
    """When the browser sends back a masked key, keep the stored one."""
    old = {p.get("id"): p.get("api_key") for p in saved.get("llm_providers", [])}
    for p in incoming.get("llm_providers", []) or []:
        if is_masked(p.get("api_key")) or (not p.get("api_key") and old.get(p.get("id"))):
            p["api_key"] = old.get(p.get("id"), "")
    return incoming


def _blocked_response(provider_type: str, text: str) -> dict:
    if provider_type == "ollama":
        return {"message": {"role": "assistant", "content": text}}
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def guarded_call(provider: dict, model: str, messages: list[dict], tools, send) -> dict:
    """Check the policy, redact, call ``send(provider, model, messages, tools, extra)``, audit."""
    if pol is None:
        return send(provider, model, messages, tools, {})
    policy = pol.load_policy()
    kind = provider_kind(provider)
    decision = pol.decide(policy, kind, model or "")
    if not decision.allowed:
        pol.audit({"purpose": "chat", "provider": kind, "model": model, "blocked": True, "reason": decision.reason}, policy)
        return _blocked_response(provider.get("type", ""),
                                 f"This message was not sent. {decision.reason} "
                                 f"You can change this in {PRODUCT_NAME} → Settings → Privacy and safety policy.")
    safe, counts = pol.redact_openai_messages(messages, policy)
    extra: dict = {}
    if kind == "openrouter":
        extra["provider"] = pol.openrouter_provider_prefs(policy)
    max_out = int(policy.get("limits", {}).get("max_output_tokens_per_call", 4096))
    extra["max_tokens"] = max_out
    resp = send(provider, model, safe, tools, extra)
    usage = (resp or {}).get("usage") or {}
    pol.audit({
        "purpose": "chat", "provider": kind, "model": model, "blocked": False,
        "chars_sent": sum(len(str(m.get("content") or "")) for m in safe), "redactions": counts,
        "input_tokens": usage.get("prompt_tokens") or (resp or {}).get("prompt_eval_count"),
        "output_tokens": usage.get("completion_tokens") or (resp or {}).get("eval_count"),
    }, policy)
    return resp
