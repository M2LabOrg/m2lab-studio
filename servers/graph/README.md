# Graph MCP server

Read-only access to the M2Lab Studio knowledge graph: the lightweight GraphRAG that the
inbox agent builds from every processed file (drawings, parts, revisions, materials,
standards, documents). Every fact keeps its source file and location.

| Tool | What it does |
|---|---|
| `graph_search(question, hops=2)` | Entities that match the question plus their neighbourhood, as cited facts |
| `where_used(part_number)` | Assemblies, drawings and documents that use a part |
| `revisions(drawing_number)` | Known revisions of a drawing and where they came from |
| `graph_stats()` | Entity and relation counts |

```bash
cd servers/graph/mcp_project
uv run graph_server.py          # stdio
```

Set `M2LAB_GRAPH_DB` to point at the graph file (default `client/kb_data/graph.db`).
The store itself lives in `studio/m2lab/graph_store.py` (stdlib only).
