"""Bridge to the existing MCP servers in this repo via ``langchain-mcp-adapters``.

The inbox pipeline reuses the servers instead of re-implementing them:

* ``guardrail``  – PII/secret detection and redaction before text reaches an LLM
* ``indexer``    – stores extracted chunks so the existing chat can cite them
* ``graph``      – the knowledge graph (also usable from the chat)
* ``document``   – optional deep extraction tools (OCR, tables) for the agent

Least privilege: child servers get a minimal environment. API keys are never
passed to them.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

from .settings import REPO_ROOT, Settings

SERVERS = {
    "guardrail": ("servers/guardrail/mcp_project", "guardrail_server.py", "light"),
    "indexer": ("servers/indexer/mcp_project", "indexer_server.py", "light"),
    "graph": ("servers/graph/mcp_project", "graph_server.py", "light"),
    "document": ("servers/document/mcp_project", "document_server.py", "heavy"),
}


def _child_env(settings: Settings) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT") if k in os.environ}
    for db in (settings.indexer_db, settings.graph_db):
        Path(db).parent.mkdir(parents=True, exist_ok=True)
    env["INDEXER_DB"] = str(settings.indexer_db)
    env["M2LAB_GRAPH_DB"] = str(settings.graph_db)
    env["M2LAB_AGENT_ROOT"] = str(REPO_ROOT / "studio")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def connection(name: str, settings: Settings) -> dict:
    rel, script, weight = SERVERS[name]
    cwd = REPO_ROOT / rel
    launch = settings.mcp_launch
    if launch == "auto":
        # light servers only need the `mcp` package, which the agent already has
        launch = "python" if weight == "light" or not shutil.which("uv") else "uv"
    if launch == "uv":
        command, args = shutil.which("uv") or "uv", ["run", "--quiet", script]
    else:
        command, args = sys.executable, [script]
    return {"transport": "stdio", "command": command, "args": args, "cwd": str(cwd), "env": _child_env(settings)}


def client_for(names: list[str], settings: Settings):
    from langchain_mcp_adapters.client import MultiServerMCPClient

    return MultiServerMCPClient({n: connection(n, settings) for n in names if n in SERVERS})


async def acall(name: str, tool: str, args: dict, settings: Settings, timeout: float = 60) -> str:
    client = client_for([name], settings)
    async with client.session(name) as session:
        result = await asyncio.wait_for(session.call_tool(tool, args), timeout=timeout)
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    if getattr(result, "isError", False):
        raise RuntimeError("\n".join(parts) or f"MCP tool {tool} failed")
    return "\n".join(parts)


async def acall_many(name: str, calls: list[tuple[str, dict]], settings: Settings, timeout: float = 120) -> list[str]:
    """Several calls on one server session (one process start)."""
    client = client_for([name], settings)
    out = []
    async with client.session(name) as session:
        for tool, args in calls:
            result = await asyncio.wait_for(session.call_tool(tool, args), timeout=timeout)
            text = "\n".join(getattr(b, "text", "") or "" for b in (result.content or []))
            if getattr(result, "isError", False):
                raise RuntimeError(text or f"MCP tool {tool} failed")
            out.append(text)
    return out


def call(name: str, tool: str, args: dict, settings: Settings, timeout: float = 60) -> str:
    return asyncio.run(acall(name, tool, args, settings, timeout))


def call_many(name: str, calls: list[tuple[str, dict]], settings: Settings) -> list[str]:
    return asyncio.run(acall_many(name, calls, settings))


async def aload_tools(names: list[str], settings: Settings, allow: set[str] | None = None) -> list:
    """LangChain tools from MCP servers, filtered to an allow-list."""
    tools = []
    client = client_for(names, settings)
    for n in names:
        try:
            ts = await client.get_tools(server_name=n)
        except Exception:
            continue
        tools += [t for t in ts if allow is None or t.name in allow]
    return tools


def parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}


def available(name: str) -> bool:
    rel, script, _ = SERVERS[name]
    return (REPO_ROOT / rel / script).exists()
