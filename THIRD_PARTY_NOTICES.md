# Third-party notices

M2Lab Studio (the `studio/` package, the Studio web UI in `client/` and the
`servers/graph` MCP server) is Apache-2.0 licensed. It uses the open-source
packages below. All of them are under permissive licences (MIT, BSD,
Apache-2.0, PSF, MIT-CMU) or, for `certifi`, MPL-2.0, which only asks that
changes to its own files are shared and does not affect this project.
**No GPL, AGPL or non-commercial dependencies are used.** PyMuPDF (AGPL) is
deliberately avoided; PDF reading uses `pypdf` and `pypdfium2`.

Versions are the ones tested in December 2026. Licences were read from each
package's own metadata (`importlib.metadata`). Re-check before each release:

```bash
python - <<'EOF'
import importlib.metadata as md, re
for d in md.distributions():
    m = d.metadata
    lic = (m.get("License-Expression") or "") + " ".join(m.get_all("Classifier") or [])
    if re.search(r"GPL|Affero|Non-?Commercial|SSPL|BUSL", lic, re.I):
        print("CHECK:", m["Name"], lic[:120])
EOF
```

## Direct dependencies of M2Lab Studio

| Package | Version | Licence | Used for |
|---|---|---|---|
| deepagents | 0.7.49 | MIT | Planning agent with subagents and skills |
| langgraph | 1.3.2 | MIT | Pipeline graph, interrupts (human review) |
| langgraph-checkpoint-sqlite | 3.2.0 | MIT | Paused jobs survive restarts |
| langchain / langchain-core | 1.6.0 / 1.9.4 | MIT | Agent middleware, tools |
| langchain-openrouter | 0.3.0 | MIT | OpenRouter models |
| langchain-openai | 1.8.8 | MIT | Ollama and OpenAI-compatible servers |
| langchain-mcp-adapters | 0.3.2 | MIT | Calling MCP servers from the agent |
| mcp | 1.30.0 | MIT | MCP client and servers |
| watchdog | 7.1.1 | Apache-2.0 | Watching the inbox folder |
| pypdf | 7.3.1 | BSD-3-Clause | PDF text |
| pypdfium2 (PDFium) | 5.15.2 | BSD-3-Clause / Apache-2.0 | PDF page previews |
| ezdxf | 1.4.5 | MIT | DXF drawings |
| openpyxl | 3.1.5 | MIT | Excel files |
| python-docx | 1.2.0 | MIT | Word files |
| Pillow | 13.0 | MIT-CMU | Images |
| pydantic | 2.14 | MIT | Structured outputs |
| PyYAML | 6.0 | MIT | Policy file |
| python-dotenv | 1.2 | BSD-3-Clause | `.env` loading |
| Flask / Flask-SocketIO | 3.1 / 5.7 | BSD-3-Clause / MIT | Web app (existing) |
| requests / httpx | 2.34 / 0.29 | Apache-2.0 / BSD-3-Clause | HTTP |

Optional extras, installed only if you ask for them:

| Package | Licence | Extra |
|---|---|---|
| reportlab | BSD | `demo` (generates the sample PDFs) |
| matplotlib | PSF-based (matplotlib licence) | `preview` (DXF preview images) |
| langfuse | MIT | `langfuse` (tracing to your own Langfuse; off unless you set `LANGFUSE_*`) |
| rapidocr 3.10 (bundles PaddleOCR PP-OCR models) | Apache-2.0 (code and models) | `scan` (reads text in photos and scans on your computer) |
| onnxruntime 1.32 | MIT | `scan` (runs the OCR models on the CPU) |
| opencv-python-headless 5.1 | Apache-2.0 | `scan` (finds and flattens the page in a photo) |
| numpy, shapely, pyclipper, omegaconf | BSD-3-Clause, BSD-3-Clause, MIT, BSD-3-Clause | `scan` (pulled in by rapidocr) |

Notable transitive packages: openai (Apache-2.0), anthropic (Apache-2.0),
langsmith (MIT, tracing stays off unless you configure it), tiktoken (MIT),
numpy (BSD-3-Clause and others), lxml (BSD-3-Clause; links libxml2, MIT),
certifi (MPL-2.0), regex (Apache-2.0 and CNRI-Python), typing-extensions (PSF-2.0).

## Fonts bundled with the Studio web UI

Served from `client/static/studio/fonts/` (no font CDN, so the page's
Content-Security-Policy stays `default-src 'self'`). Latin subset, variable
weight, taken from the Fontsource 5.3.1 packages. Licence texts sit next to
the files.

| Font | Licence | Used for |
|---|---|---|
| Fraunces (The Fraunces Project Authors) | SIL OFL 1.1 | Headings and the wordmark |
| Inter (The Inter Project Authors) | SIL OFL 1.1 | Body text |

## Other parts of the repository

The existing MCP servers in `servers/` have their own dependency lists. See
[docs/license-audit.md](docs/license-audit.md).

## Models and services

M2Lab Studio does not ship any AI model. You connect your own: an OpenRouter
account (their terms and each model provider's terms apply) or a model you run
yourself (its own licence applies).
