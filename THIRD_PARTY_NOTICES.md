# Third-party notices

M2Lab Studio (the `studio/` package, the Studio web UI in `client/` and the
`servers/graph` MCP server) is Apache-2.0 licensed. It uses the open-source
packages below. All of them are under permissive licences (MIT, BSD,
Apache-2.0, PSF, MIT-CMU) or, for `certifi`, MPL-2.0, which only asks that
changes to its own files are shared and does not affect this project.
**No GPL, AGPL or non-commercial dependencies are used.** PyMuPDF (AGPL) is
deliberately avoided; PDF reading uses `pypdf`, `pypdfium2` and `pdfplumber`.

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
| pdfplumber | 0.11.10 | MIT | PDF layout: columns, headings, tables, equations |
| pdfminer.six | 20260107 | MIT | PDF glyphs and positions (used by pdfplumber) |
| ezdxf | 1.4.5 | MIT | DXF drawings |
| openpyxl | 3.1.5 | MIT | Excel files |
| python-docx | 1.2.0 | MIT | Word files |
| Pillow | 13.0 | MIT-CMU | Images |
| pydantic | 2.14 | MIT | Structured outputs |
| PyYAML | 6.0 | MIT | Policy file |
| python-dotenv | 1.2 | BSD-3-Clause | `.env` loading |
| Flask / Flask-SocketIO | 3.1 / 5.7 | BSD-3-Clause / MIT | Web app (existing) |
| requests / httpx | 2.34 / 0.29 | Apache-2.0 / BSD-3-Clause | HTTP |
| numpy | 2.5 | BSD-3-Clause (and 0BSD, MIT, Zlib, CC0 parts) | Forecasting harness models and metrics |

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
| statsforecast 2.1 | Apache-2.0 | `forecast` (AutoETS, AutoARIMA, AutoTheta) |
| chronos-forecasting 3.0 | Apache-2.0 | `forecast-foundation` (Chronos-2/3/Bolt runner) |
| timesfm 3.0 | Apache-2.0 | `forecast-foundation` (TimesFM 2.5 runner) |
| tabicl 2.2 | BSD-3-Clause | `forecast-foundation` (TabICL v2 tabular model) |
| causalpfn 0.1.5 | CausalPFN License v1.0 (Apache-2.0 wording) | `forecast-foundation` (causal effect estimates) |

The `forecast` extra pulls in statsmodels (BSD-3-Clause), scipy (BSD-3-Clause),
coreforecast, utilsforecast and fugue (Apache-2.0), narwhals and formulaic (MIT),
patsy, cloudpickle and threadpoolctl (BSD), and tqdm (MPL-2.0 and MIT; MPL only
covers changes to tqdm's own files). `forecast-foundation` pulls in PyTorch
(BSD-3-Clause), transformers, accelerate and huggingface-hub (Apache-2.0),
safetensors (Apache-2.0), einops (MIT) and scikit-learn (BSD-3-Clause).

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

## Scripts bundled with the classic chat

Served from `client/static/vendor/` instead of public CDNs, so the classic chat
loads no third-party code and works offline. Copied unchanged from npm; see
`client/static/vendor/LICENSES.md`.

| Package | Version | Licence | Used for |
|---|---|---|---|
| socket.io-client | 4.5.4 | MIT | Chat connection |
| marked | 18.4.1 | MIT | Markdown in answers |
| DOMPurify | 3.5.1 | Apache-2.0 (dual MPL-2.0) | Strips scripts from rendered answers |
| highlight.js (@highlightjs/cdn-assets) | 11.9.0 | BSD-3-Clause | Code highlighting |

## Other parts of the repository

The existing MCP servers in `servers/` have their own dependency lists. See
[docs/license-audit.md](docs/license-audit.md).

## Forecasting foundation models (optional, downloaded only when you switch them on)

Weights are not bundled. When you enable a backend with `M2LAB_FORECAST_BACKENDS`,
the runner downloads them from Hugging Face on first use and they run on your
machine. Licences checked on 12 December 2026 from the model cards:

| Model | Owner | Weights licence | Status in M2Lab Studio |
|---|---|---|---|
| Chronos-2, Chronos-3, Chronos-Bolt | Amazon | Apache-2.0 | allowed (`chronos`) |
| TimesFM 2.5 | Google | Apache-2.0 | allowed (`timesfm`) |
| TabICL v2 | Inria (soda-inria) | BSD-3-Clause | allowed (`tabicl`) |
| CausalPFN | vdblm | Apache-2.0 | allowed (`causalpfn`) |
| Toto | Datadog | Apache-2.0 | compatible, no runner yet |
| Mitra | AutoGluon (Amazon) | Apache-2.0 | compatible, no runner yet |
| TabPFN 2.6 / 3 | Prior Labs | TabPFN licence: **non-commercial**, gated | blocked unless you set `M2LAB_ALLOW_NONCOMMERCIAL_MODELS=1`; reports then carry a warning |
| Moirai 2.0 | Salesforce | CC-BY-NC-4.0 (**non-commercial**) | not supported |
| TiRex | NXAI | NXAI community licence (commercial terms for larger companies) | not supported |
| Do-PFN | (research code) | no clear licence for official weights found | not supported |

## Models and services

M2Lab Studio does not ship any AI model. You connect your own: an OpenRouter
account (their terms and each model provider's terms apply) or a model you run
yourself (its own licence applies).
