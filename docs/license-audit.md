# Dependency License Audit

> Last updated: 2026-04-19. Re-run before each public release.
>
> Purpose: verify every dependency is compatible with the project's Apache 2.0 licence before publishing to `m2laborg/devan`.

---

## Summary

| Status | Count |
|---|---|
| ✅ Compatible (MIT / BSD / Apache 2.0) | all |
| ✅ Previously AGPL — now resolved | 2 |

**All blockers resolved.** `pymupdf`/`pymupdf4llm` (AGPL 3.0) replaced with `docling` (MIT) + `pypdf` (MIT) in the `document` server. See §Blockers for migration record.

---

## MCP Servers

Studio uses four servers: guardrail, indexer, graph and document. Indexer and graph depend only on `mcp` (MIT). The seven other servers were removed on 12 Dec 2026.

### document

| Package | Version spec | License | Compatible? |
|---|---|---|---|
| mcp | ≥1.26.0 | MIT | ✅ |
| docling | ≥2.0.0 | MIT (IBM) | ✅ |
| pandas | ≥2.0.0 | BSD-3-Clause | ✅ |
| openpyxl | ≥3.1.0 | MIT | ✅ |
| pypdf | ≥4.0.0 | MIT | ✅ |
| python-docx | ≥1.1.0 | MIT | ✅ |
| anthropic | ≥0.40.0 | MIT | ✅ |

### guardrail

| Package | Version spec | License | Compatible? |
|---|---|---|---|
| mcp | ≥1.0.0 | MIT | ✅ |

---

## Web app (`client/`)

| Package | Version spec | License | Compatible? |
|---|---|---|---|
| flask | ≥3.1.3 | BSD-3-Clause | ✅ |
| python-dotenv | ≥1.2.4 | BSD-3-Clause | ✅ |
| segno | ≥1.6 | BSD-3-Clause | ✅ (QR codes for pairing a phone; pure Python) |

### Browser code served by the app (`client/static/studio/vendor/`)

| Package | Version | License | Compatible? |
|---|---|---|---|
| force-graph (Glow look of the graph) | 1.52.1 | MIT | ✅ |
| 3d-force-graph (3D look of the graph) | 1.80.3 | MIT | ✅ |
| three, three-spritetext | 0.187, 1.x | MIT | ✅ |
| d3 modules, kapsule and other bundled helpers | various | ISC / MIT / BSD-3-Clause | ✅ |
| dompurify (inside force-graph) | 3.5.1 | MPL-2.0 OR Apache-2.0, used under Apache-2.0 | ✅ |

The full list is in `client/static/studio/vendor/THIRD-PARTY.md`. Considered and left out: Cosmograph
(CC-BY-NC-4.0, non-commercial) and Reagraph (Apache-2.0, but needs React, which Studio does not use).

The older classic chat and its Socket.IO, requests, httpx and python-docx dependencies were removed.

---

## Blockers and Resolutions

### ✅ PyMuPDF / pymupdf4llm — RESOLVED (was AGPL 3.0)

**Affected server:** `document`

**Resolution (2026-04-19):** Replaced `pymupdf` and `pymupdf4llm` with `docling` (MIT, IBM) for full extraction and `pypdf` (MIT) for lightweight page-count metadata. It is now Apache 2.0 compatible.

- `document/mcp_project/document_server.py` — targeted edits; all pymupdf call sites replaced.
- Its `pyproject.toml` was updated accordingly.

**Trade-offs accepted:**
- `analyze_pdf_structure` now performs full docling conversion instead of a lightweight page scan (slower but correct).
- `page_range` parameter in `extract_pdf` is kept for API compatibility but docling always converts the full document; table/figure filtering by page still works via provenance.
- `describe_figures` now uses docling's `generate_picture_images=True` to extract embedded images instead of rendering pages with PyMuPDF.

---

## Re-audit Checklist

Run this before each public release:

```bash
# Install pip-licenses in each venv, then:
pip-licenses --format=markdown --with-urls
```

Or use `uv run pip-licenses` within each `mcp_project/` environment.
