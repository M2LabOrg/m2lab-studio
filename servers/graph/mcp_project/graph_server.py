"""Graph MCP server: the M2Lab Studio knowledge graph, for any MCP host.

Lets the existing chat (or Claude Desktop, VS Code ...) ask relationship
questions across every file processed by the inbox agent:

    graph_search("which assemblies use AC-1042?")
    where_used("AC-1042")
    revisions("AC-1042")

Every fact comes with its source file and location, so answers can be cited.

Storage: one SQLite file (``M2LAB_GRAPH_DB``, default client/kb_data/graph.db).
Read-only: this server never writes to the graph.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, os.environ.get("M2LAB_AGENT_ROOT", str(REPO / "studio")))

from m2lab.graph_store import GraphStore, format_context  # noqa: E402

DB = Path(os.environ.get("M2LAB_GRAPH_DB", REPO / "client" / "kb_data" / "graph.db"))
mcp = FastMCP("graph")


def _store() -> GraphStore:
    return GraphStore(DB)


@mcp.tool()
def graph_search(question: str, hops: int = 2) -> str:
    """Find entities (drawings, parts, revisions, materials, standards, documents) related to a question,
    with cited facts. Use for relationship questions: where used, what references what, what changed.

    Args:
        question: Natural-language question or an identifier such as a part number.
        hops: How far to follow relations from the matching entities (1-3).
    """
    res = _store().search(question, hops=max(1, min(int(hops), 3)))
    return format_context(res)


@mcp.tool()
def where_used(part_number: str) -> str:
    """List the drawings, assemblies and documents that use or list a part number, with quantities and sources."""
    edges = _store().where_used(part_number)
    if not edges:
        return f"No usage of {part_number} found in the knowledge graph."
    lines = [f"{part_number} is used in:"]
    for e in edges:
        lines.append(f"- {e['src'].split(':', 1)[1]} ({e['rel']}) — {e['file']} ({e['loc']}) {e.get('snippet') or ''}")
    return "\n".join(lines)


@mcp.tool()
def revisions(drawing_number: str) -> str:
    """List the known revisions of a drawing and the files they came from."""
    revs = _store().revisions_of(drawing_number)
    if not revs:
        return f"No revisions of {drawing_number} known."
    return json.dumps([{"revision": r["props"].get("rev"), "file": r["file"], "location": r["loc"]} for r in revs], indent=1)


@mcp.tool()
def graph_stats() -> str:
    """Counts of entities by type and number of relations in the knowledge graph."""
    return json.dumps(_store().stats(), indent=1)


if __name__ == "__main__":
    mcp.run()
