"""Other ways to reach a model, added by an extension. Public Studio has none of its own.

Studio normally asks the model in Settings. An extension can add a connection that answers for some work
instead, when the person chose it there. Two kinds of work ask first: ``"ask"`` (questions about files) and
``"review"`` (everything done for a file in the inbox). Without a connection nothing changes.

A connection is an object with these parts::

    provider = "name"                                  # its name in the policy, the audit log and Settings.provider
    use(settings, work, rel_path) -> Settings | None   # settings for this work (``dataclasses.replace``), or None: not mine
    policy(settings, policy) -> dict                   # Studio's policy for its calls; may only add to the owner's rules
    model(settings, policy, max_tokens, reasoning)     # a LangChain chat model
    price(model) -> (in, out) | None                   # dollars per million tokens, for the estimates shown first
    label(settings) -> str                             # what people read, such as "Name · model"
    spending(settings, policy) -> dict | None          # optional: what it spent, for the ring in the menu. None: not in use
        # {"name", "spent", "cap", "renews": "5 January", "open": the name of its section in Settings}, in dollars

Its calls still pass the gateway: folder rules, redaction, the budget and the audit log. ``rel_path`` is the file's
place in the inbox, or None for a question about every file.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .settings import Settings

log = logging.getLogger("m2lab.connections")
BUILT_IN = {"openrouter", "ollama", "openai-compatible", "copilot", "azure_foundry", "none", ""}

_added: dict[str, Any] = {}


def add(connection: Any) -> None:
    if connection.provider in BUILT_IN:
        raise ValueError(f"{connection.provider!r} is one of Studio's own providers")
    _added[connection.provider] = connection


def remove(provider: str) -> None:
    _added.pop(provider, None)


def get(provider: str) -> Any | None:
    return _added.get(provider)


def pick(settings: Settings, work: str, rel_path: str | None = None) -> Settings:
    """The settings to use for this work: a connection's own, or the ones given."""
    for c in list(_added.values()):
        try:
            mine = c.use(settings, work, rel_path)
        except Exception as exc:  # a broken extension must not stop Studio
            log.error("Connection %s was not used: %s", c.provider, type(exc).__name__)
            continue
        if mine is not None:
            return mine
    return settings


def policy_for(settings: Settings, policy: dict) -> dict:
    """Studio's policy, as it applies to the connection these settings belong to."""
    c = get(settings.provider)
    return c.policy(settings, policy) if c else policy


def spending(settings: Settings, policy: dict) -> list[tuple[str, dict]]:
    """(provider, what it spent) for each connection that is in use and keeps count."""
    out = []
    for c in list(_added.values()):
        try:
            d = c.spending(settings, policy) if hasattr(c, "spending") else None
        except Exception as exc:  # a broken extension must not hide Studio's own spend
            log.error("Connection %s did not say what it spent: %s", c.provider, type(exc).__name__)
            continue
        if isinstance(d, dict):
            out.append((c.provider, d))
    return out


def told(settings: Settings, policy: dict, history: list[dict] | None) -> list[dict]:
    """The earlier turns of a chat that may go with the next question.

    An earlier answer can quote a file that folder rules keep away from this connection, when another model wrote
    it. So with folder rules, only the turns this connection answered itself (``via``) go along."""
    turns = list(history or [])
    if get(settings.provider) is None or not policy.get("folders"):
        return turns
    out = []
    for q, a in zip(turns, turns[1:]):
        if q.get("role") == "user" and a.get("role") != "user" and a.get("via") == settings.provider:
            out += [q, a]
    return out


def plain_words(exc: Exception) -> str:
    """The message of an error whose words were written for the person (``for_owner``), else ""."""
    return str(exc) if getattr(exc, "for_owner", False) else ""
