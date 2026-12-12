# MCP Design & Deploy

A framework for designing, developing, and deploying MCP (Model Context Protocol) servers with a web-based client UI.

## Project Structure

```
servers/           MCP servers that Studio calls (each with mcp_project/ subdirectory)
  guardrail/       PII and secret detection and redaction
  indexer/         SQLite chunk index with cited answers (Ask)
  graph/           Read-only knowledge graph
  document/        Optional deep extraction: OCR, tables
studio/            M2Lab Studio: LangGraph pipeline, Deep Agents agent, tests
client/            M2Lab Studio web app (Flask): app.py, studio_routes.py, access_guard.py
docs/              Project documentation
```

## Running MCP Servers

Each server lives in `servers/<name>/mcp_project/` and runs via:

```bash
cd servers/<name>/mcp_project
uv sync
uv run <server_name>.py
```

## Running the Studio

```bash
pip install -e "./studio[dev]" -r client/requirements.txt
m2lab studio
# Opens at http://localhost:5001/studio (the old classic chat has been removed)
```

## Conventions

- MCP servers use FastMCP (mcp >= 1.27, < 2: mcp 2.x drops mcp.server.fastmcp)
- Python 3.10+ required
- Package manager: `uv`
- Each server has its own `pyproject.toml` and `uv.lock` in `mcp_project/`
- Design system: "Zen Design System" (Japanese minimalist)
