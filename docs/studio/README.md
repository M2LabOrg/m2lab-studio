# M2Lab Studio: how it works

## The pipeline

Each drop (a file, or a folder treated as one package) runs through a **recipe**:
an ordered list of steps. The default recipe, *Smart inbox*, is:

| Step | Who does it | What happens |
|---|---|---|
| Read the files | Extractor | Deterministic reading of PDF, DXF, images, Excel/ODS/CSV, Word, ODT and text. PDFs are read layout-aware (see [PDF reading](pdf-reading.md)). Every value gets an evidence id such as `F1:TB3` for the agent and a readable place such as "Page 3 · Box 1" for people. |
| Hide personal data | Guardrail MCP server | PII and secrets are replaced before any model sees the text. Text that looks like instructions to an AI is flagged. |
| Quick checks | Rule checker | Missing title block fields, untoleranced dimensions, revision mismatches, BOM vs drawing, duplicates, history against earlier drops. No AI needed. |
| Agent review | Inbox agent, with *reviewer* and *cross-checker* subagents | A Deep Agent decides what each file is, reads the matching playbook in `studio/m2lab/skills/`, corrects the extraction, records cited findings and links entities in the graph. Remarks that something is missing are shown as one "Missing details" card that names each of them. |
| Ask me to approve | You | A LangGraph `interrupt()`. The job waits, even across restarts, until you approve, correct or reject. |
| Save report and Excel | Publisher | `report.md` (cited), `extraction.xlsx`, `result.json` in `outbox/<job>/`. |
| Add to knowledge base | Indexer MCP server | Text chunks with source references, for cited answers. |
| Link in knowledge graph | Graph MCP server | Drawings, parts, revisions, materials and standards become nodes and edges. |

Publishing steps always come after approval, so a rejection publishes nothing.

## Projects, chats and history

A **project** is a folder inside the inbox (`inbox/<project>/`) plus the chats about it.
Create one from the project menu in Ask or the Inbox. Each file or folder you add to a
project is processed on its own (a marker file, `.m2lab-project`, tells the watcher), and
uploads and sample files go into the project you have selected (phone scans still go to the
main inbox for now).

- **Scoped answers.** A project's chats only use that project's files, and the project's
  folder rules apply to them: if `private/**` is local-only, its chats are too. In *All files*,
  sources from a folder whose rules keep them from the current model are left out, and the
  answer says how many.
- **History.** Chats are stored on this computer only (`outbox/.state/projects.db`). Turn
  *Save new chats in this project* off to make every new chat temporary, tick *Temporary chat*
  for one conversation, or delete chats one by one or all at once. Removing a project
  deletes its chats; its folder and files stay where they are.
- **Work beside the chat.** The right-hand panel lists the project's files as slim threads
  with live progress. Open one to see its latest steps, or jump straight to its review.

## Recipes

Recipes are readable step lists, not node graphs. In **Recipes**, describe what you
want in a sentence and the agent drafts one (through the policy gateway; without a
model a keyword-based draft is used). Then reorder, remove or add steps, add
instructions for the agent, let it use the Document MCP server, or tick
*Keep these files on this computer* so only a local model may see them.

Recipes are matched by folder patterns (`drawings/**`, `*.dxf`). Built-in templates:
Smart inbox, Drawing design review (always asks for approval), BOM check,
Document digest, Index only (no AI), Forecast and plan (see [forecasting.md](forecasting.md)).

## Human review

A job pauses for you when there are critical findings, the file type is uncertain,
a file contains text that tries to instruct an AI, or the recipe says *always*.
`M2LAB_HITL=off` turns automatic pauses off; `always` reviews everything.
In the Studio you see why it paused, the findings so far, and the fields that were
read, which you can correct before approving. On the command line:
`m2lab run FILE --hitl always`.

To hear about it when Studio is behind other windows, turn on **Settings > Inbox > Tell me when a file needs my
review**. The browser then shows a notification while a Studio tab is open. It is off until you ask for it, applies to
that browser only, and is made on your computer: nothing is sent to a notification service.

## The agent

Built with [Deep Agents](https://github.com/langchain-ai/deepagents) on
[LangGraph](https://github.com/langchain-ai/langgraph):

- **Tools**: `list_files`, `read_section`, `search_evidence`, `classify_file`, `set_field`,
  `add_items`, `record_finding`, `link_entities`, `graph_search`, `finish`. All file text is
  wrapped as untrusted content; tools refuse evidence ids that do not exist.
- **Planning** (`write_todos`), **subagents** and **skills** (playbooks read from a
  read-only `/skills/` folder).
- **No shell**: `execute` and `delete` are removed by a middleware. The agent's file
  system is a sandboxed workspace per job.
- **Policy gateway middleware** on every model call (see [policy-gateway.md](policy-gateway.md)).

## Knowledge graph (GraphRAG)

A single SQLite file (`client/kb_data/graph.db`): nodes, edges with their source file
and location, and full-text search. Questions find seed nodes, expand two hops, and
the facts are given to the model as numbered citations `[G1]`. The read-only
`servers/graph` MCP server exposes `graph_search`, `where_used`, `revisions` and
`graph_stats` to any MCP host.

To ask about your projects from Claude Desktop, with Studio's privacy rules applied, use `m2lab mcp`: see
[claude-desktop.md](claude-desktop.md).

## Models

OpenRouter (your key), Ollama, any OpenAI-compatible server, or none. You can switch back
and forth: your key and the models you picked on each side are remembered. On either side,
one model can read the text and a second one can look at pictures. Set them in the
first-run screen or **Settings → Model**, and use **Test connection**.

For local models, Settings recommends the ones we tested and warns about the rest. The test was
11 questions about four published papers on a 16 GB MacBook Pro (22 December 2026): Gemma 4 12B gave no
wrong answers but missed one when asked again later, and Qwen3.5 9B gave 2. It is a small test, so always
check the sources. Studio unloads an
Ollama model on the same computer after 2 minutes without a question, to give its memory back
(`M2LAB_LOCAL_IDLE_S`, in seconds; `0` leaves it to Ollama).

## Backup

Settings → Backup (or `m2lab backup` and `m2lab restore`) saves and restores all of Studio's data, never the API key. See [backup.md](backup.md).

**Extensions** (optional, off unless named in `M2LAB_EXTENSIONS`): packages that add owner-only pages. See [extensions.md](extensions.md).
