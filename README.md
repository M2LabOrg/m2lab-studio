# M2Lab Studio

> Drop any file. An AI agent reads it, checks it, asks you when it's unsure, and makes it searchable with sources.
> Open source, runs on your computer, works with your own OpenRouter key or a local model. By [M2Lab.io](https://github.com/M2LabOrg).

[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/protocol-MCP-purple)](https://modelcontextprotocol.io)
[![LangGraph](https://img.shields.io/badge/agents-LangGraph%20%2B%20Deep%20Agents-1f5f53)](studio/)

[![Watch the M2Lab Studio demo (5 minutes, with captions)](docs/assets/studio-demo-video.png)](https://youtu.be/tYnpy5XgUF4)

<sub>Watch the 5-minute demo, with captions: forecasting, engineering drawings, review and approval, then receipts and handwritten notes scanned from a phone. The sample files are fictitious.</sub>

**[Try it live at m2lab.io/studio](https://www.m2lab.io/studio)**: a demo in your browser with sample files, nothing to install.

![M2Lab Studio reviewing a pump assembly drawing: values boxed on the page, and issues to Agree with or Dismiss before you approve](docs/assets/studio-job.png)

---

## Try it on your computer

Open Terminal and run:

```bash
git clone https://github.com/M2LabOrg/m2lab-studio.git && cd m2lab-studio
make demo-local      # no Docker needed
```

Studio opens at **http://localhost:5001/studio** with four sample files. Pick a model (or "No AI for now") and watch them
get processed. The first run takes a few minutes; if Python is missing, it offers to set it up for you. Press Ctrl+C to stop.

**Prefer Docker?** Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) ("Apple silicon" on an M-series Mac),
open it once and wait for *Engine running*. Then open a **new** Terminal window and run `make demo`.
It downloads a ready-made image instead of building one, so it starts much sooner.

Stuck? See [the install guide](docs/studio/install.md).

## What it does

| | |
|---|---|
| **Any file** | PDF, DXF drawings, images, Excel/ODS/CSV, Word/ODT, text. The agent works out what each file is and follows the right playbook. Engineering drawings are one use case; data in general is the point. |
| **Extraction first** | Title blocks, dimensions and tolerances, BOMs, revision tables, notes, tables. Every value keeps a pointer to where it came from. Exported to Excel, JSON and a cited report. |
| **Review agent** | Flags missing information, inconsistencies (drawing vs BOM, title block vs revision table, a new file vs history) and standards issues. Every finding cites its evidence; uncited claims are rejected. |
| **You stay in control** | When something looks wrong, the job pauses (LangGraph interrupt). Approve, correct or reject; nothing is published before you decide. Paused jobs survive restarts. |
| **Ask your files** | Questions answered from a lightweight knowledge graph (GraphRAG on SQLite) plus the indexed text, with sources. |
| **Projects and chats** | A project is a folder in your inbox plus its chats. Its chats only look at its files and follow its folder rules. Chats are saved on your computer, or kept temporary; delete one or all at any time. The work running in a project shows beside the chat. |
| **Recipes, not wiring** | Describe what you want ("check supplier datasheets, never send them to the cloud") and the agent drafts a readable step list you can reorder. Each step names the agent or MCP server doing it. |
| **Watch it work** | Live steps, the agent's plan, every tool call and the knowledge graph, in a calm UI that also works on your phone. |

<p>
<img src="docs/assets/studio-inbox.png" width="49%" alt="The Inbox: files waiting for your review, and files already done with their issue counts">
<img src="docs/assets/studio-review.png" width="49%" alt="A file held for review because it contains text that tries to instruct an AI">
</p>
<p>
<img src="docs/assets/studio-projects.png" width="49%" alt="Projects: each keeps its own files and chats">
<img src="docs/assets/studio-graph.png" width="49%" alt="Knowledge graph of drawings, parts, materials and standards">
</p>
<p>
<img src="docs/assets/studio-settings.png" width="76%" alt="Settings: this month's AI spend against a monthly cap, shown as a ring that also sits in the sidebar">
<img src="docs/assets/studio-phone.png" width="22%" alt="A paired phone is a scanner only: snap receipts for a trip and they are filed on your computer">
</p>

<sub>Screenshots use the fictitious sample files from `make demo-local`. The spend figures are sample numbers.</sub>

## Safe by default

Every AI call, from the agent and from Ask, passes a **local policy gateway** you control in Settings
(or `m2lab-policy.yaml`, see [the example](m2lab-policy.example.yaml)):

- Personal data and secrets are hidden before anything leaves your computer (patterns from the Guardrail MCP server, plus your own).
- Allow or block providers and models (free endpoints are blocked by default), local-only and no-AI modes, per-folder rules.
- OpenRouter routing restricted to zero-data-retention providers that don't train on your data.
- Budgets per file, and an audit log of every call (where it went, how much, what was hidden; never the content).
- Dropped files are treated as untrusted: prompt-injection text is flagged and the file is held for you; the agent has no shell and cannot write outside its workspace.
- Binds to `localhost`. Phone access is opt-in with a pairing code.

**Privacy:** M2Lab collects nothing. Cloud models see the (redacted) text you send them; use a local model to keep everything on your computer. See [PRIVACY.md](PRIVACY.md).

Details: [docs/studio/security-model.md](docs/studio/security-model.md) · [docs/studio/policy-gateway.md](docs/studio/policy-gateway.md)

> **Use at your own risk.** M2Lab Studio is free software provided "as is", without warranty (see [LICENSE](LICENSE)).
> AI output can be wrong: check findings before you rely on them. You are responsible for the data you send to
> third-party AI providers and for following their terms.

## How it works

Each dropped file runs through a **LangGraph** pipeline. The review step is a **Deep Agent** (deepagents) that plans
with a to-do list, reads its playbook skills and hands work to two subagents. The approval step is a LangGraph interrupt,
saved to SQLite, so a paused job survives a restart. This diagram is drawn from the compiled graph of the default
recipe (`python -m m2lab.diagram`), and a test fails if it goes out of date.

<!-- agent-diagram:begin (generated by python -m m2lab.diagram) -->
```mermaid
flowchart TD
  drop(["A file lands in the inbox"])
  extract["Read the files<br/><small>Extractor</small>"]
  drop --> extract
  guard["Hide personal data<br/><small>Guardrail MCP server</small>"]
  extract --> guard
  triage["Quick checks<br/><small>Rule checker</small>"]
  guard --> triage
  agent["Agent review<br/><small>Inbox agent (+ reviewer and cross-checker)</small>"]
  triage --> agent
  review_gate{{"Ask me to approve<br/><small>pauses for you (LangGraph interrupt)</small>"}}
  agent --> review_gate
  export["Save report and Excel<br/><small>Publisher</small>"]
  review_gate --> export
  knowledge["Add to knowledge base<br/><small>Indexer MCP server</small>"]
  export --> knowledge
  graph_link["Link in knowledge graph<br/><small>Graph MCP server</small>"]
  knowledge --> graph_link
  finalize(["Done: cited report, Excel, searchable"])
  graph_link --> finalize
  subgraph deep ["Deep Agent (deepagents)"]
    planner["Inbox agent<br/><small>plans with a to-do list, reads skills</small>"]
    reviewer["reviewer subagent<br/><small>checklist, cited findings</small>"]
    cross["cross-checker subagent<br/><small>other files and the graph</small>"]
    planner --> reviewer
    planner --> cross
  end
  agent -.-> planner
```
<!-- agent-diagram:end -->

Recipes change which steps run (a forecasting recipe swaps the agent review for *Plan the forecast* and *Backtest and
forecast*), but every recipe keeps the approval gate before anything is published.

More: [docs/studio/README.md](docs/studio/README.md) (architecture, recipes, human review, models) ·
[phone access](docs/studio/phone-access.md) · [the `m2lab` CLI](studio/README.md)

## Models

- **OpenRouter** with your own key: setup offers two ready-made choices, *Everyday* (DeepSeek V4.1 Flash) and *Careful* (DeepSeek V4 Pro), or pick any model they offer. With only a key in `.env`, the default is `anthropic/claude-sonnet-4.5`.
- **Local**: Ollama, LM Studio, vLLM, llama.cpp or any OpenAI-compatible server.
- **No AI**: extraction, rule checks, knowledge graph and search still work.

## Reviewer accuracy

A small [benchmark](benchmark/reviewer/) of drawings, BOMs and a specification with 8 planted mistakes and 2 clean
packages. The rule checker alone finds all 5 rule-type mistakes with no false alarms. The other 3 need judgement
across files, which is the agent's job: the two models below found 2 and 3 of them.

| Reviewer | Found | Rule checks | Judgement | False alarms | Cost | Time |
|---|---|---|---|---|---|---|
| Rules only (no AI) | 5 of 8 | 5/5 | 0/3 | 0 | $0.00 | 25 s |
| DeepSeek V4 Pro | 7 of 8 | 5/5 | 2/3 | 11 | $0.82 | 84 min, one case at a time |
| DeepSeek V4.1 Flash | 8 of 8 | 5/5 | 3/3 | 69, in 14 rows of the main list | $0.28 | 3 min, ten cases at once |

<sub>One run each for all ten cases through OpenRouter, so expect other runs to differ: V4.1 Flash on 2 January 2027, the
others on 18 December 2026. Another V4.1 Flash run on 2 January 2027 gave 90. Studio folds smaller points under "Also noticed"
and shows remarks about missing details as one card, which is why 69 take only 14 rows. A false alarm is any critical,
major or minor finding that is not one of the planted mistakes. Many are fair engineering points, some are repeats and
a few are misreadings. V4 Pro missed a shaft material that breaks the specification.
[Full results, method and limits](benchmark/reviewer/README.md).</sub>

## MCP servers

Studio calls these MCP servers, which live in this repository. Each is an independent Python package you can also use from Claude Desktop or any MCP host.

| Server | Description | Key formats |
|--------|-------------|-------------|
| [`guardrail`](servers/guardrail/) | PII and secret detection and redaction, safety checks | — |
| [`indexer`](servers/indexer/) | SQLite chunk index with cited answers | any text |
| [`graph`](servers/graph/) | Read-only knowledge graph: search, where-used, revisions | — |
| [`document`](servers/document/) | Extract and reason over documents | PDF, Word, Excel, PowerPoint, HTML |

For example, the document server, with [uv](https://docs.astral.sh/uv/) installed and the full path to your own copy:

```json
{
  "mcpServers": {
    "m2lab-document": {
      "command": "uv",
      "args": ["run", "--directory", "/full/path/to/m2lab-studio/servers/document/mcp_project", "document_server.py"]
    }
  }
}
```

To ask about your own projects and see what waits for review from Claude Desktop, use Studio's read-only
connection: [set it up in three steps](docs/studio/claude-desktop.md).

## Contributing

Contributions are welcome! Please open an issue first to discuss what you'd like to change. See [CONTRIBUTING.md](CONTRIBUTING.md).
Licences of all dependencies: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (permissive only).

## Security

Please report vulnerabilities per the [Security Policy](SECURITY.md).

## License

[Apache License 2.0](LICENSE) — © M2Lab.io
