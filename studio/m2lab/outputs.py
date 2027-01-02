"""Write a job's results: JSON, an Excel workbook, and a cited Markdown report."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import gaps
from .repeats import is_aside
from .rules import DOC_TYPES

SEV_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}
SEV_ICON = {"critical": "🔴", "major": "🟠", "minor": "🟡", "info": "🔵"}


def _safe_sheet(name: str) -> str:
    return re.sub(r"[\[\]:*?/\\]", "_", name)[:31]


def _cell(v):
    """Neutralise spreadsheet formula injection from untrusted files."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def safe_markdown(text: str) -> str:
    """A report quotes files and models. Whatever opens it must not run HTML from them, or fetch their pictures."""
    return re.sub(r"<(?!br>)(?=[A-Za-z/!?])", "&lt;", text).replace("![", "!\\[")


def shown(x: dict) -> dict:
    """An issue as the reviewer left it: their edit, where they made one, over the agent's wording."""
    return {**x, **(x.get("user_edit") or {})}


def corrected_text(files: list[dict]) -> list[tuple[dict, dict]]:
    """(file, passage) for every passage the reviewer retyped because it was read wrongly."""
    return [(f, e) for f in files for e in f.get("evidence", []) if e.get("user_text")]


def write_excel(job: dict, path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1A1A2E")

    def sheet(title: str, columns: list[str], rows: list[list]):
        ws = wb.create_sheet(_safe_sheet(title))
        ws.append([_cell(c) for c in columns])
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
        for r in rows:
            ws.append([_cell(v) for v in r])
        for i, col in enumerate(columns, start=1):
            width = max([len(str(col))] + [len(str(r[i - 1])) for r in rows[:200] if len(r) >= i] + [8])
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(width + 2, 60)
        ws.freeze_panes = "A2"
        return ws

    files = job["files"]
    sheet("Files", ["File ID", "Name", "Type", "Confidence", "Kind", "Pages", "SHA-256"],
          [[f["file_id"], f["name"], DOC_TYPES.get(f.get("doc_type"), f.get("doc_type")), f.get("doc_type_confidence"),
            f["kind"], f["page_count"], f["sha256"][:16]] for f in files])
    sheet("Title block", ["File", "Field", "Value", "Evidence", "Location", "Set by"],
          [[f["name"], k, v["value"], v["evidence"], v.get("loc", ""), v.get("by", "rules")]
           for f in files for k, v in f["title_block"].items()])
    sheet("Dimensions", ["File", "ID", "Type", "Nominal", "Tolerance", "Fit", "Text", "Location"],
          [[f["name"], d["id"], d.get("type"), d.get("nominal"), d.get("tolerance"), d.get("fit"), d.get("text"), d.get("loc")]
           for f in files for d in f["dimensions"]])
    sheet("BOM", ["File", "ID", "Item", "Part number", "Description", "Material", "Qty", "Location"],
          [[f["name"], r["id"], r.get("item"), r.get("part_number"), r.get("description"), r.get("material"), r.get("qty"), r.get("loc")]
           for f in files for r in f["bom"]])
    sheet("Revisions", ["File", "ID", "Rev", "Description", "Date", "By", "Location"],
          [[f["name"], r["id"], r.get("rev"), r.get("description"), r.get("date"), r.get("by"), r.get("loc")]
           for f in files for r in f["revisions"]])
    ws = sheet("Findings", ["Severity", "Category", "Title", "Detail", "Recommendation", "Evidence", "Source"],
               [[y["severity"], y["category"], y["title"], y["detail"], y.get("recommendation", ""),
                 ", ".join(y["evidence"]), y["origin"] + (" · edited by you" if y.get("user_edit") else "")]
                for y in sorted(map(shown, job["findings"]), key=lambda x: SEV_ORDER.get(x["severity"], 9))])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    review = job.get("review") or {}
    verdict_of = {x.get("id"): x.get("review") or {} for x in job["findings"]}
    if review.get("verdicts") or review.get("markups"):
        names = {f["file_id"]: f["name"] for f in files}
        titles = {x.get("id"): shown(x)["title"] for x in job["findings"]}
        rows = [["Issue", "", "", "", titles.get(fid, fid), v.get("verdict", ""), v.get("reason", "")]
                for fid, v in verdict_of.items() if v]
        rows += [["Note" if m.get("kind") == "pin" else "Box", names.get(m.get("file_id"), m.get("file_id")), m.get("page"),
                  f"{round(m.get('x', 0) * 100)}%, {round(m.get('y', 0) * 100)}%", titles.get(m.get("finding_id"), ""), "", m.get("text", "")]
                 for m in review.get("markups") or []]
        sheet("Review", ["Kind", "File", "Page", "Position (across, down)", "Issue", "Verdict", "Text"], rows)
    fixed = corrected_text(files)
    if fixed:
        ws = sheet("Corrected text", ["File", "Where", "Your text", "What Studio read"],
                   [[f["name"], e.get("label") or e.get("loc", ""), e["user_text"], e.get("text", "")] for f, e in fixed])
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
    del wb["Sheet"]
    wb.save(path)


def _cite(ids: list[str], evidence_index: dict) -> str:
    parts = []
    for i in ids[:6]:
        loc = evidence_index.get(i)
        parts.append(f"`{i}`" + (f" ({loc})" if loc else ""))
    return ", ".join(parts)


def _finding_lines(x: dict, job: dict, ev: dict, level: str) -> list[str]:
    L: list[str] = []
    L.append(f"{level} {SEV_ICON.get(x['severity'], '')} {x['title']}")
    L.append("")
    L.append(f"**{x['severity'].title()}** · {x['category'].replace('_', ' ')} · found by {x['origin']}")
    L.append("")
    if x.get("detail"):
        L += [x["detail"], ""]
    if x.get("recommendation"):
        L += [f"**Recommendation:** {x['recommendation']}", ""]
    L += [f"Evidence: {_cite(x['evidence'], ev)}", ""]
    if x.get("user_edit"):
        orig = next((y for y in job["findings"] if y.get("id") == x.get("id")), x)
        L += [f"*Edited by you. The agent said: {orig['title']} ({orig['severity']}).*", ""]
    if x.get("review"):
        rv = x["review"]
        L += [f"**Reviewer:** {'agreed' if rv.get('verdict') == 'agree' else 'dismissed'}"
              + (f" — {rv['reason']}" if rv.get("reason") else ""), ""]
    return L


def write_report(job: dict, path: Path) -> str:
    files = job["files"]
    ev = {}
    for f in files:
        for e in f["evidence"]:
            ev[e["id"]] = f"{f['name']}, {e.get('loc', '')}"
        for sec in ("dimensions", "bom", "revisions", "notes"):
            for r in f.get(sec, []):
                ev.setdefault(r["id"], f"{f['name']}, {r.get('loc', '')}")
    findings = [shown(x) for x in job["findings"]]
    sev_counts = {s: sum(1 for x in findings if x["severity"] == s) for s in SEV_ORDER}
    L = [f"# {job['name']}", ""]
    L.append(f"*Processed {job.get('processed_at', '')} · {job.get('mode_label', '')} · status: {job.get('status', '')}*")
    L.append("")
    if job.get("summary"):
        L += ["## Summary", "", job["summary"], ""]
    L += ["## At a glance", "",
          "| File | Type | Key facts |", "|---|---|---|"]
    for f in files:
        tb = f["title_block"]
        facts = []
        for k in ("drawing_number", "title", "revision", "material", "scale"):
            if k in tb:
                facts.append(f"{k.replace('_', ' ')}: **{tb[k]['value']}**")
        facts.append(f"{len(f['dimensions'])} dims · {len(f['bom'])} BOM rows · {len(f['revisions'])} revisions")
        L.append(f"| {f['name']} | {DOC_TYPES.get(f.get('doc_type'), '?')} ({int((f.get('doc_type_confidence') or 0) * 100)}%) | "
                 f"{'<br>'.join(facts)} |")
    L += ["", f"## Review findings ({sev_counts['critical']} critical, {sev_counts['major']} major, "
               f"{sev_counts['minor']} minor, {sev_counts['info']} info)", ""]
    if not findings:
        L.append("No issues found.")
    ordered = sorted(findings, key=lambda x: (is_aside(x), SEV_ORDER.get(x["severity"], 9)))
    first_aside = next((x for x in ordered if is_aside(x)), None) if any(not is_aside(x) for x in ordered) else None
    for row in gaps.together(ordered):
        if row[0] is first_aside:
            L += ["## Also noticed", "", "*Smaller points that are unlikely to stop the work.*", ""]
        if len(row) > 1:
            L += [f"### {SEV_ICON.get(row[0]['severity'], '')} {gaps.HEADING} ({len(row)})", ""]
        for x in row:
            L += _finding_lines(x, job, ev, "####" if len(row) > 1 else "###")
    if job.get("forecasts"):
        from .forecast.report import _text

        L += ["## Forecasts", ""]
        for fid, fc in job["forecasts"].items():
            L += [f"### {_text(fc['file'])}: {_text(fc['target'])}, {fc['first_period']} to {fc['last_period']}", "",
                  _text(fc["summary"]), "",
                  f"Best model **{fc['best_label']}** (MASE {fc['mase']:.2f}). Full report: "
                  f"[{fc['outputs'].get('report', '')}]({fc['outputs'].get('report', '')}) · "
                  f"[HTML]({fc['outputs'].get('html', '')}) · [Excel]({fc['outputs'].get('excel', '')})", ""]
    if job.get("corrections"):
        L += ["## Corrections made by the agent", ""]
        for c in job["corrections"]:
            L.append(f"- {c['field']}: `{c.get('old')}` → **{c['new']}** ({_cite(c['evidence'], ev)}, confidence {c['confidence']})")
        L.append("")
    if job.get("review"):
        r = job["review"]
        L += ["## Human review", "", f"- Decision: **{r.get('action')}**" + (f" — {r['note']}" if r.get("note") else "")]
        vs = r.get("verdicts") or []
        if vs:
            L.append(f"- Issues agreed: {sum(v.get('verdict') == 'agree' for v in vs)}, dismissed: {sum(v.get('verdict') == 'dismiss' for v in vs)}")
        marks = r.get("markups") or []
        if marks:
            names = {f["file_id"]: f["name"] for f in files}
            titles = {x.get("id"): x["title"] for x in job["findings"]}
            L += ["", "### Notes on the pages", ""]
            for m in marks:
                about = f" (about: {titles[m['finding_id']]})" if m.get("finding_id") in titles else ""
                L.append(f"- {names.get(m.get('file_id'), m.get('file_id'))}, page {m.get('page')}, "
                         f"{'box' if m.get('kind') == 'box' else 'note'} at {round(m.get('x', 0) * 100)}% across, "
                         f"{round(m.get('y', 0) * 100)}% down: {m.get('text') or '(no text)'}{about}")
        L.append("")
    fixed = corrected_text(files)
    if fixed:
        L += ["## Text you corrected", ""]
        for f, e in fixed:
            L += [f"**{f['name']}, {e.get('label') or e.get('loc', '')}**", "", e["user_text"], ""]
    L += ["## Files", ""]
    for f in files:
        L.append(f"- `{f['file_id']}` {f['rel_path']} · {f['kind']} · sha256 `{f['sha256'][:12]}`")
        for w in f["warnings"]:
            L.append(f"  - ⚠ {w}")
    L += ["", "---", "*Generated by M2Lab Studio. Findings are decision support, not certification: check before acting.*"]
    text = safe_markdown("\n".join(L))
    path.write_text(text)
    return text


def write_json(job: dict, path: Path) -> None:
    slim = dict(job)
    slim["files"] = [{k: v for k, v in f.items() if k not in {"previews_abs"}} for f in job["files"]]
    path.write_text(json.dumps(slim, indent=2, default=str))
