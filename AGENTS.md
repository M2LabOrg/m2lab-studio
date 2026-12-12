# MCP Design & Deploy

A framework for designing, developing, and deploying MCP (Model Context Protocol) servers with a web-based client UI.

## Project Structure

```
servers/           Production MCP servers (each with mcp_project/ subdirectory)
  excel-retriever/ Intelligent Excel file analysis (demo/standalone)
  excel-pipeline/  Robust Excel extraction, modelling, validation & export
  pdf-extractor/   PDF extraction for LLM/RAG pipelines
  prompt-engineering/ Prompt templates and PDF summarisation
  guardrail/       LLM output safety validation
  webdesign/       React website generation
client/            M2Lab Studio web app (Flask): app.py, studio_routes.py, access_guard.py
misc/              Demos, learning notebooks, scratch work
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

- MCP servers use FastMCP (mcp >= 1.26.0)
- Python 3.10+ required
- Package manager: `uv`
- Each server has its own `pyproject.toml` and `uv.lock` in `mcp_project/`
- Design system: "Zen Design System" (Japanese minimalist)
