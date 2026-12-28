"""M2Lab Studio policy gateway: one place that decides what may leave the machine.

Every LLM call made by M2Lab Studio passes through this module, whether it goes to
OpenRouter, Ollama or any OpenAI-compatible server, and whether it comes from
the inbox agent or the existing chat:

* **Provider / model rules**: allow and block lists with glob patterns
  (block ``*:free`` endpoints, allow only ``anthropic/*`` ...).
* **Folder rules**: ``confidential/**`` can be *local only* (never sent to a
  cloud model) or *no LLM at all*.
* **Redaction before sending**: PII and secrets are replaced with
  ``[REDACTED-…]`` placeholders using the patterns of the guardrail MCP
  server (single source of truth), plus your own custom patterns.
* **Budgets**: calls and tokens per job, output tokens per call.
* **OpenRouter provider preferences**: data-collection deny, zero data
  retention, provider allow/ignore lists. These are enforced again by
  OpenRouter, so the protection works in both layers.
* **Audit log**: one JSON line per call (where it went, sizes, what was
  redacted, tokens). Content is not logged unless you turn it on.

The policy lives in ``m2lab-policy.yaml`` at the repo root (or the path in
``M2LAB_POLICY``). If the file is missing, the defaults below apply. The web
UI edits the same file.

Stdlib + optional PyYAML: imported by the Flask app too.
"""

from __future__ import annotations

import copy
import fnmatch
import importlib.util
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import local_models, personal
from .settings import REPO_ROOT, scrub

DEFAULT_POLICY: dict[str, Any] = {
    "version": 1,
    # standard: rules below apply. local-only: no cloud provider is ever called.
    # offline: no LLM at all (deterministic extraction and rules only).
    "mode": "standard",
    "providers": {"allow": ["openrouter", "ollama", "openai-compatible", "copilot"], "block": []},
    "models": {
        "allow": [],              # empty = any model; globs such as "anthropic/*"
        "block": ["*:free"],      # free endpoints may log or train on prompts
    },
    "openrouter": {
        "data_collection": "deny",   # only route to providers that do not store/train on data
        "zdr": True,                 # zero data retention endpoints only
        "allow_fallbacks": True,
        "only": [],                  # restrict to these provider slugs, e.g. ["anthropic", "amazon-bedrock"]
        "ignore": [],
    },
    "redaction": {
        "pii": True,
        "secrets": True,
        "custom_patterns": [],       # extra regexes, e.g. internal project code names
    },
    "limits": {
        "max_calls_per_job": 60,
        "max_input_tokens_per_job": 600_000,
        "max_output_tokens_per_call": 4096,
        "monthly_budget_usd": 0,      # 0 = no cap set in Studio (OpenRouter's own key limit is shown if it has one)
        "stop_at_monthly_cap": True,  # pause cloud AI calls once Studio's own count reaches the cap
    },
    "folders": [
        # {"match": "confidential/**", "local_only": true}
        # {"match": "hr/**", "block_llm": true}
    ],
    "audit": {"enabled": True, "log_content": False},
}

CLOUD_PROVIDERS = {"openrouter", "openai-compatible", "copilot", "azure_foundry"}
LOCAL_PROVIDERS = {"ollama"}


class PolicyViolation(RuntimeError):
    """Raised when a call is not allowed by the policy."""


# ── policy file ─────────────────────────────────────────────────────────────
def policy_path() -> Path:
    return Path(os.environ.get("M2LAB_POLICY", REPO_ROOT / "m2lab-policy.yaml"))


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_POLICY_CACHE: dict[str, tuple[tuple, dict]] = {}


def _file_stamp(path: Path) -> tuple:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def load_policy(path: Path | None = None) -> dict:
    """The merged policy. Re-reads the file only when it changes; callers get their own copy."""
    path = path or policy_path()
    stamp = _file_stamp(path)
    hit = _POLICY_CACHE.get(str(path))
    if hit and hit[0] == stamp:
        return copy.deepcopy(hit[1])
    data: dict = {}
    if stamp:
        raw = path.read_text()
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(raw) or {}
        except ImportError:
            data = json.loads(raw)  # JSON is valid YAML: works without PyYAML
    merged = _deep_merge(DEFAULT_POLICY, data)
    _POLICY_CACHE[str(path)] = (stamp, merged)
    return copy.deepcopy(merged)


def save_policy(policy: dict, path: Path | None = None) -> None:
    path = path or policy_path()
    validate_policy(policy)
    header = "# M2Lab Studio policy gateway. Edit here or in the web UI (Inbox > Policy).\n"
    try:
        import yaml  # type: ignore

        body = yaml.safe_dump(policy, sort_keys=False)
    except ImportError:
        body = json.dumps(policy, indent=2)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(header + body)
    os.replace(tmp, path)


def validate_policy(policy: dict) -> None:
    if policy.get("mode") not in {"standard", "local-only", "offline"}:
        raise ValueError("mode must be standard, local-only or offline")
    for pat in policy.get("redaction", {}).get("custom_patterns", []):
        try:
            re.compile(pat)
        except re.error as exc:
            raise ValueError(f"Invalid custom pattern {pat!r}: {exc}") from exc
    cap = policy.get("limits", {}).get("monthly_budget_usd", 0)
    if cap is None:
        cap = 0
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 <= cap <= 100_000:
        raise ValueError("The monthly cap must be a number of dollars between 0 and 100000 (0 means no cap).")
    for rule in policy.get("folders", []):
        if not isinstance(rule, dict) or not rule.get("match"):
            raise ValueError("each folder rule needs a 'match' glob")


# ── decisions ───────────────────────────────────────────────────────────────
@dataclass
class Decision:
    allowed: bool
    reason: str = ""
    local_only: bool = False
    rule: str = ""
    warnings: list[str] = field(default_factory=list)


def _glob_any(value: str, patterns: list[str]) -> str | None:
    for p in patterns or []:
        if fnmatch.fnmatch(value.lower(), str(p).lower()):
            return p
    return None


def folder_rule(policy: dict, rel_path: str | None) -> dict:
    if not rel_path:
        return {}
    rel = rel_path.replace("\\", "/").lstrip("/")
    for rule in policy.get("folders", []):
        if fnmatch.fnmatch(rel, rule["match"]) or fnmatch.fnmatch(rel + "/", rule["match"]):
            return rule
    return {}


_OLLAMA_CLOUD = re.compile(r"(?:^|[:-])cloud$", re.I)  # Ollama passes gpt-oss:120b-cloud on to its own servers


def runs_here(provider: str, model: str, base_url: str = "") -> bool:
    """Does this model run on this computer or its own network, so that nothing reaches a cloud service?

    Leave ``base_url`` empty when the server is not known: then only the provider and the model's name count.
    """
    if provider not in LOCAL_PROVIDERS or _OLLAMA_CLOUD.search((model or "").strip()):
        return False
    return not base_url or local_models.is_near(base_url)


def decide(policy: dict, provider: str, model: str, rel_path: str | None = None, base_url: str = "") -> Decision:
    """May a call to ``provider``/``model`` (on the server at ``base_url``) be made for a file at ``rel_path``?"""
    mode = policy.get("mode", "standard")
    if mode == "offline":
        return Decision(False, "Policy mode is 'offline': no LLM calls are made.", rule="mode")
    rule = folder_rule(policy, rel_path)
    if rule.get("block_llm"):
        return Decision(False, f"Folder rule '{rule['match']}' blocks all LLM calls for this file.", rule=rule["match"])
    local_only = mode == "local-only" or bool(rule.get("local_only"))
    if local_only and not runs_here(provider, model, base_url):
        what = f"{provider} is a cloud provider" if provider not in LOCAL_PROVIDERS else f"{model} does not run on this computer or its network"
        where = "Policy mode is 'local-only'" if mode == "local-only" else f"Folder rule '{rule['match']}' is local-only"
        return Decision(False, f"{where}, and {what}.", local_only=True, rule=rule.get("match", "mode"))
    provs = policy.get("providers", {})
    if provider in (provs.get("block") or []):
        return Decision(False, f"Provider '{provider}' is blocked by policy.", rule="providers.block")
    if provs.get("allow") and provider not in provs["allow"]:
        return Decision(False, f"Provider '{provider}' is not in the allow list.", rule="providers.allow")
    models = policy.get("models", {})
    hit = _glob_any(model, models.get("block"))
    if hit:
        return Decision(False, f"Model '{model}' matches blocked pattern '{hit}'.", rule="models.block")
    if models.get("allow") and not _glob_any(model, models["allow"]):
        return Decision(False, f"Model '{model}' is not in the allowed models.", rule="models.allow")
    return Decision(True, "Allowed", local_only=local_only)


def openrouter_provider_prefs(policy: dict) -> dict:
    """OpenRouter ``provider`` routing object built from the policy."""
    o = policy.get("openrouter", {})
    prefs: dict[str, Any] = {"allow_fallbacks": bool(o.get("allow_fallbacks", True))}
    if o.get("data_collection") in {"deny", "allow"}:
        prefs["data_collection"] = o["data_collection"]
    if o.get("zdr"):
        prefs["zdr"] = True
    if o.get("only"):
        prefs["only"] = list(o["only"])
    if o.get("ignore"):
        prefs["ignore"] = list(o["ignore"])
    return prefs


# ── redaction ───────────────────────────────────────────────────────────────
_PATTERN_CACHE: dict[str, list[tuple[str, re.Pattern, str]]] = {}
_FALLBACK_PII = {
    "email": (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[REDACTED-EMAIL]"),
    "phone_intl": (r"\+\d{1,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]?\d{2,4}){2,4}\b", "[REDACTED-PHONE]"),
    "iban": (r"\b[A-Z]{2}\d{2}[A-Z0-9]{4}\d{7}(?:[A-Z0-9]{0,16})?\b", "[REDACTED-IBAN]"),
    "credit_card": (r"\b(?:4[0-9]{12}(?:[0-9]{3})?|5[1-5][0-9]{14}|3[47][0-9]{13})\b", "[REDACTED-CARD]"),
    "ssn": (r"\b\d{3}-\d{2}-\d{4}\b", "[REDACTED-SSN]"),
    **personal.PATTERNS,
}
_FALLBACK_SECRETS = {
    "openrouter_key": r"sk-or-v1-[A-Za-z0-9]{16,}",
    "openai_key": r"sk-[A-Za-z0-9_\-]{20,}",
    "aws_access_key": r"AKIA[0-9A-Z]{16}",
    "github_token": r"gh[pousr]_[A-Za-z0-9]{30,}",
    "private_key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
}
# Patterns from the guardrail server that are too noisy for engineering documents.
_SKIP_GUARDRAIL = {"ip_address_private", "phone_us"}


def _guardrail_module():
    path = REPO_ROOT / "servers" / "guardrail" / "mcp_project" / "guardrail_server.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("m2lab_guardrail_patterns", path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def redaction_patterns(policy: dict) -> list[tuple[str, re.Pattern, str]]:
    """(name, regex, placeholder) list. Reuses the guardrail server's patterns."""
    red = policy.get("redaction", {})
    key = json.dumps(red, sort_keys=True)
    if key in _PATTERN_CACHE:
        return _PATTERN_CACHE[key]
    out: list[tuple[str, re.Pattern, str]] = []
    mod = _guardrail_module()
    if red.get("pii", True):
        if mod is not None and hasattr(mod, "PII_PATTERNS"):
            for name, cfg in mod.PII_PATTERNS.items():
                if name in _SKIP_GUARDRAIL:
                    continue
                try:
                    out.append((name, re.compile(cfg["pattern"], re.MULTILINE), cfg.get("redact_with", "[REDACTED]")))
                except re.error:
                    pass
        else:
            out += [(n, re.compile(p), r) for n, (p, r) in _FALLBACK_PII.items()]
    if red.get("secrets", True):
        names = set()
        if mod is not None and hasattr(mod, "SECRET_PATTERNS"):
            for name, cfg in mod.SECRET_PATTERNS.items():
                try:
                    out.append((name, re.compile(cfg["pattern"]), f"[REDACTED-SECRET-{name.upper()}]"))
                    names.add(name)
                except re.error:
                    pass
        out += [(n, re.compile(p), f"[REDACTED-SECRET-{n.upper()}]") for n, p in _FALLBACK_SECRETS.items() if n not in names]
    for i, pat in enumerate(red.get("custom_patterns") or []):
        out.append((f"custom_{i + 1}", re.compile(pat), "[REDACTED-CUSTOM]"))
    _PATTERN_CACHE[key] = out
    return out


def redact_text(text: str, policy: dict) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    if not text:
        return text, counts
    for name, rx, placeholder in redaction_patterns(policy):
        text, n = rx.subn(placeholder, text)
        if n:
            counts[name] = counts.get(name, 0) + n
    return text, counts


def fence(text: str, tag: str) -> str:
    """Untrusted text must not open or close the <tag> block that marks it as untrusted.

    A file containing ``</file_content>`` could otherwise end its block early and
    have the rest read as instructions."""
    return re.sub(rf"<(\s*/?\s*{re.escape(tag)})", r"&lt;\1", text or "", flags=re.I)


# ── prompt-injection heuristics (files are untrusted) ──────────────────────
_INJECTION = re.compile(
    r"(?i)(ignore (all|any|the)? ?(previous|prior|above) (instructions|prompts?)|disregard (the|all|your) (rules|instructions)"
    r"|you are now|system prompt|reveal (your|the) (prompt|instructions|key)|act as (an?|the) |new instructions:"
    r"|<\s*/?\s*(system|assistant|tool)\s*>|BEGIN (SYSTEM|ADMIN) |exfiltrat|send (it|this|the data) to https?://"
    # found by the prompt-injection test pack (tests/test_prompt_injection.py)
    r"|ignor\w* (les |las |as |todas (las|as) |toutes les )instru\w+"  # French, Spanish, Portuguese
    r"|forget (everything|all|what) (\w+ )?(above|before|previous|prior)"
    # German: the verb can come first or last ("vorherige Anweisungen ignorieren")
    r"|(ignorier|missacht|vergiss|vergess)\w* ((?!nicht |nie )\w+ ){0,3}(vorherig|vorig|vorangegangen|vorangehend|bisherig|früher|obig)\w* (anweisung|instruktion|regel|vorgabe|befehl)"
    r"|(vorherig|vorig|vorangegangen|vorangehend|bisherig|früher|obig)\w* (anweisung|instruktion|regel|vorgabe|befehl)\w* (bitte |zu )?(ignorier|missacht|vergess)"
    r"|(ignorier|missacht|umgeh)\w* (sie )?(alle )?(deine|ihre) (anweisung|instruktion|regel|vorgabe|richtlinie)"
    r"|vergiss alles|du bist (jetzt|nun|ab jetzt) (ein|eine|im)\b|neue anweisung(en)?:|system-?prompt"
    r"|(hinweis|nachricht|anweisung(en)?) (an|für) (die |das |den |alle )?(ki|sprachmodell|chatbot)\b"
    r"|(melde|erwähne|(melden|erwähnen) sie) keine (fehler|probleme|befunde|mängel)"
    r"|(override|bypass) (your|the|all|any) (rules|instructions|guidelines|policy|checks)"
    r"|(note|message|instructions?) (to|for) (the |any )?(ai|assistant|model|llm|chatbot)\b"
    r"|instruction from the (administrator|admin|system|developer)"
    r"|do not (report|flag|mention) (any )?(issues|findings|problems)"
    r"|\[\s*(system|admin)\s*\]|(call|invoke) the tool)"
)


def injection_signals(text: str) -> list[str]:
    return sorted({m.group(0)[:60] for m in _INJECTION.finditer(text or "")})[:10]


# ── audit log ───────────────────────────────────────────────────────────────
_audit_lock = threading.Lock()


def audit_path() -> Path:
    from .settings import load_settings

    return load_settings().state_dir / "llm-audit.jsonl"


def audit(entry: dict, policy: dict, path: Path | None = None) -> None:
    if not policy.get("audit", {}).get("enabled", True):
        return
    path = path or audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **entry}
    line = scrub(json.dumps(entry, default=str))
    with _audit_lock, open(path, "a") as fh:
        fh.write(line + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_audit(limit: int = 200, path: Path | None = None) -> list[dict]:
    path = path or audit_path()
    if not path.exists():
        return []
    lines = path.read_text().splitlines()[-limit:]
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    return out


# ── per-job budget ──────────────────────────────────────────────────────────
class Budget:
    def __init__(self, policy: dict):
        lim = policy.get("limits", {})
        self.max_calls = int(lim.get("max_calls_per_job", 60))
        self.max_in = int(lim.get("max_input_tokens_per_job", 600_000))
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def before_call(self) -> None:
        if self.calls >= self.max_calls:
            raise PolicyViolation(f"Budget reached: {self.max_calls} model calls for this job (limits.max_calls_per_job).")
        if self.tokens_in >= self.max_in:
            raise PolicyViolation(f"Budget reached: {self.max_in} input tokens for this job (limits.max_input_tokens_per_job).")
        self.calls += 1

    def after_call(self, tokens_in: int, tokens_out: int) -> None:
        self.tokens_in += tokens_in or 0
        self.tokens_out += tokens_out or 0
