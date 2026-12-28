# `m2lab`: the M2Lab Studio agent runtime

This package is the engine behind M2Lab Studio: the watched inbox, the LangGraph
pipeline, the Deep Agent, the policy gateway and the knowledge graph. The web UI
lives in [`../client`](../client) and talks to it through `client/studio_routes.py`.

```bash
pip install -e "studio[demo,preview]"   # from the repository root
```

Easier: `make run-local` from the repository root sets up `.venv` with Python 3.11+ and everything Studio needs,
then starts it. Afterwards, `source .venv/bin/activate` gives you the `m2lab` command. See [install](../docs/studio/install.md).

| Command | What it does |
|---|---|
| `m2lab studio` | Start the web app (the Studio at `/studio`) with the inbox worker |
| `m2lab demo` | Copy sample files into the inbox and watch it (no browser) |
| `m2lab watch` | Watch the inbox and process what lands in it |
| `m2lab run PATH...` | Process files or folders once and print a summary (`--hitl always` to review on the terminal) |
| `m2lab ask "question"` | Ask the knowledge graph and knowledge base |
| `m2lab samples DIR` | Write the sample files |
| `m2lab forecast [FILE] --demo` | Build, backtest and explain a forecast (see [forecasting](../docs/studio/forecasting.md)) |
| `m2lab mcp` | Let Claude Desktop or another MCP app read your projects, read-only (see [setup](../docs/studio/claude-desktop.md)) |
| `m2lab doctor` | Check model, MCP servers and folders |

Everything is configured from the Studio's first-run screen, or with environment
variables (see [`../.env.example`](../.env.example)). The main ones:

| Variable | Default | |
|---|---|---|
| `M2LAB_INBOX` / `M2LAB_OUTBOX` | `./inbox` / `./outbox` | Watched folder and results |
| `OPENROUTER_API_KEY`, `M2LAB_MODEL` | | Your OpenRouter key and model |
| `M2LAB_LLM_PROVIDER` | `openrouter` if a key is set | `openrouter`, `ollama`, `openai-compatible`, `none` |
| `M2LAB_LLM_BASE_URL` | | Server address for local models |
| `M2LAB_HITL` | `auto` | Review: `auto`, `always`, `off` |
| `M2LAB_POLICY` | `./m2lab-policy.yaml` | Policy file |
| `M2LAB_PRODUCT_NAME` | `M2Lab Studio` | Rename the product in one place |

## Layout

| Module | |
|---|---|
| `extract/` | Deterministic reading of any file type (PDF, DXF, images, Excel, ODS, CSV, Word, text) with evidence ids |
| `rules.py` | Type guess and instant checks (drawings, BOMs, data, cross-file, history) |
| `pipeline.py` | The recipe-driven LangGraph: read → privacy → checks → agent → approval → export → knowledge → graph |
| `agent.py` | The Deep Agent: tools, subagents (reviewer, cross-checker), skills, tool deny-list |
| `skills/` | Playbooks the agent reads per file type (`SKILL.md`) |
| `llm.py`, `policy.py` | Model factory and the policy gateway middleware |
| `graph_store.py` | Lightweight GraphRAG on SQLite (nodes, edges, FTS5, k-hop retrieval) |
| `recipes.py` | Recipe catalogue, templates, drafting from a goal |
| `watcher.py`, `ledger.py` | Safe inbox watching and the job ledger |
| `forecast/` | Forecasting harness: detection, profiling, backtests, models, hierarchy, drivers, what-if, explanations, optional foundation backends |

Tests: `cd studio && python -m pytest` (no network needed; the agent is tested with a scripted model).
