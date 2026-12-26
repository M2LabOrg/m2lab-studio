"""Write a forecast's outputs: SVG charts, a cited report (Markdown and HTML), Excel and JSON."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from . import charts

FILES = {"report": "forecast-report.md", "html": "forecast-report.html", "excel": "forecast.xlsx",
         "json": "forecast.json", "chart": "forecast.svg", "models_chart": "model-comparison.svg",
         "scenarios_chart": "scenarios.svg"}


def _f(v, d=2):
    if v is None:
        return "–"
    if isinstance(v, float):
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:.{d}f}"
    return str(v)


def _md_safe(s: str) -> str:
    """Untrusted names inside Markdown tables: no pipes, no HTML, no links."""
    return re.sub(r"[|<>\[\]`]", " ", str(s))[:80]


def write_all(r: dict, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    written = {}
    fc = r["forecast"]
    bands = {int(k): (v["low"], v["high"]) for k, v in fc["intervals"].items()}
    target = r["plan"]["target"]
    (out / FILES["chart"]).write_text(charts.forecast_chart(
        f"{target}: history and {len(fc['values'])}-period forecast ({fc['model_label']})", r["history_labels"],
        r["history"], fc["labels"], fc["values"], bands, [a["index"] for a in r["profile"].get("anomalies", [])]))
    written["chart"] = FILES["chart"]
    bt = r["backtest"]
    items = [(bt["models"][k]["label"], bt["models"][k]["mase"]) for k in bt["ranking"]]
    (out / FILES["models_chart"]).write_text(charts.bar_chart(
        "Backtest accuracy (MASE, lower is better)", items, ref=1.0, ref_label="MASE 1 (in-sample seasonal naive error)",
        highlight=bt["models"][r["best"]]["label"]))
    written["models_chart"] = FILES["models_chart"]
    scen = {s["name"]: s["forecast"] for s in r.get("scenarios", []) if "forecast" in s}
    if scen:
        (out / FILES["scenarios_chart"]).write_text(charts.forecast_chart(
            f"What-if scenarios for {target}", r["history_labels"], r["history"], fc["labels"], fc["values"],
            {}, None, scen, max_hist=36))
        written["scenarios_chart"] = FILES["scenarios_chart"]
    md = markdown(r, written)
    (out / FILES["report"]).write_text(md)
    written["report"] = FILES["report"]
    (out / FILES["html"]).write_text(html_report(r, written, out))
    written["html"] = FILES["html"]
    write_excel(r, out / FILES["excel"])
    written["excel"] = FILES["excel"]
    from .harness import slim

    (out / FILES["json"]).write_text(json.dumps(slim(r), indent=1, default=str))
    written["json"] = FILES["json"]
    return written


def _text(s: str) -> str:
    """Prose that may contain untrusted names: no HTML, no Markdown links or images; [FCn] citations kept."""
    s = re.sub(r"[<>`\x00\x01]", "", str(s))
    s = re.sub(r"\[(FC\d+)\]", "\x00\\1\x01", s)
    s = s.replace("[", "(").replace("]", ")").replace("!(", "(")
    return s.replace("\x00", "[").replace("\x01", "]")


def _cite(text: str, facts: dict) -> str:
    text = _text(text)
    return re.sub(r"\[(FC\d+)\]", lambda m: f"[{m.group(1)}]" if m.group(1) in facts else "", text)


def markdown(r: dict, files: dict) -> str:
    p, bt, fc = r["plan"], r["backtest"], r["forecast"]
    facts = {f["id"]: f for f in r["facts"]}
    L = [f"# Forecast: {_md_safe(p['target'])} ({_md_safe(r['file'])})", "",
         f"*{r['frequency_label'].capitalize()} data · horizon {len(fc['values'])} · best model: "
         f"**{_md_safe(fc['model_label'])}** · {r['seconds']} s*", ""]
    for w in r.get("licence_warnings", []):
        L += [f"> ⚠ **Licence:** {_text(w)}", ""]
    L += ["## Summary", "", _cite(r["summary"], facts), ""]
    if r.get("summary_by") != "harness":
        L += [f"*Written by the {r['summary_by']}.*", ""]
    L += [f"![Forecast]({files['chart']})", "", "## Forecast", "",
          "| Period | Forecast | " + " | ".join(f"{lv}% range" for lv in sorted(fc["intervals"], key=int)) + " |",
          "|---|---:|" + "---:|" * len(fc["intervals"])]
    for i, lab in enumerate(fc["labels"]):
        ranges = " | ".join(f"{_f(v['low'][i])} – {_f(v['high'][i])}" for _, v in sorted(fc["intervals"].items(), key=lambda kv: int(kv[0])))
        L.append(f"| {lab} | {_f(fc['values'][i])} | {ranges} |")
    L += ["", "## How the models compared", "",
          f"Rolling-origin backtest: {len(bt['origins'])} windows of {bt['horizon']} periods, the same windows for every model.",
          "", f"![Model comparison]({files['models_chart']})", "",
          "| Rank | Model | MASE | sMAPE % | MAPE % | MAE | RMSE | Bias | 80% cover | 95% cover |",
          "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for i, k in enumerate(bt["ranking"], 1):
        m = bt["models"][k]
        L.append(f"| {i} | {'**' if k == r['best'] else ''}{_md_safe(m['label'])}{'**' if k == r['best'] else ''} | "
                 f"{_f(m['mase'])} | {_f(m.get('smape'), 1)} | {_f(m.get('mape'), 1)} | {_f(m['mae'])} | {_f(m['rmse'])} | "
                 f"{_f(m['bias'])} | {_f(m.get('coverage_80'), 0)} | {_f(m.get('coverage_95'), 0)} |")
    skipped = [(m["label"], m["skipped"]) for m in bt["models"].values() if "skipped" in m]
    if skipped:
        L += ["", "Not scored: " + "; ".join(f"{_md_safe(a)} ({_md_safe(b)})" for a, b in skipped) + "."]
    an = r["profile"].get("anomalies") or []
    if an:
        L += ["", "## Anomalies", "", "| Period | Value | Expected | Difference |", "|---|---:|---:|---:|"]
        for a in an:
            L.append(f"| {a['label']} | {_f(a['value'])} | {_f(a['expected'])} | {_f(a['pct'], 1)}% |")
        L += ["", "Anomalies are flagged, not removed" if not p["clean"]["fix_anomalies"] else
              "Anomalies were replaced by the expected value before modelling", ""]
    if r.get("drivers"):
        L += ["", "## What drives it", "", "| Driver | Effect | 95% range | Clear? |", "|---|---:|---:|---|"]
        for d in r["drivers"]:
            if d.get("elasticity") is not None:
                eff = f"{d['elasticity']:+.2f}% per +1%"
                rng = f"{d['elasticity_low']:+.2f} to {d['elasticity_high']:+.2f}"
            else:
                eff = f"{d['lift_pct']:+.1f}%" + (" when on" if d["binary"] else " per unit")
                rng = f"{d['lift_low_pct']:+.1f}% to {d['lift_high_pct']:+.1f}%"
            L.append(f"| {_md_safe(d['driver'])} | {eff} | {rng} | {'yes' if d['significant'] else 'no'} |")
        for c in r.get("causal", []):
            cf = c.get("causal_foundation")
            if cf and "ate" in cf:
                L.append(f"\nCausalPFN average effect of {_md_safe(c['driver'])}: **{_f(cf['ate'])}** per period.")
            elif cf and "error" in cf:
                L.append(f"\nCausalPFN could not run: {_md_safe(cf['error'])}.")
        em = r.get("effects_model") or {}
        how = (f"a pooled regression over {em.get('series')} series with one fixed effect per series"
               if em.get("level") == "panel" else "a regression on the total")
        L += ["", f"*Effects come from {how} (log scale, with trend and season; {em.get('observations', '?')} "
                  f"observations). They show association in this history, not proof of cause.*"]
    if r.get("scenarios"):
        L += ["", "## What-if scenarios", ""]
        if "scenarios_chart" in files:
            L += [f"![Scenarios]({files['scenarios_chart']})", ""]
        L += ["| Scenario | Changes | Total | vs baseline |", "|---|---|---:|---:|",
              f"| Baseline | (no change) | {_f(sum(fc['values']))} | – |"]
        for s in r["scenarios"]:
            if "error" in s:
                L.append(f"| {_md_safe(s['name'])} | ⚠ {_md_safe(s['error'])} | – | – |")
            else:
                L.append(f"| {_md_safe(s['name'])} | {_md_safe(', '.join(s['changes']))} | {_f(s['total'])} | "
                         f"{_f(s['difference_pct'], 1)}% |")
    h = r.get("hierarchy")
    if h:
        L += ["", "## Hierarchy", "",
              f"{len(h['nodes'])} series ({' → '.join(_md_safe(x) for x in reversed(h['levels']))}), each with its own best model, "
              f"reconciled with **{h['method']}** so every level adds up (coherent: {h['coherent']}).", "",
              "Backtest MASE by method (lower is better): " + ", ".join(f"{k} {v:.2f}" for k, v in h["methods_scored"].items()), "",
              "| Series | Model | Next period | Horizon total |", "|---|---|---:|---:|"]
        for i, name in enumerate(h["nodes"][:60]):
            L.append(f"| {'  ' * h['node_level'][i]}{_md_safe(name)} | {_md_safe(h['per_node'][i]['label'])} | "
                     f"{_f(h['forecast'][i][0])} | {_f(sum(h['forecast'][i]))} |")
    L += ["", "## Plan", ""]
    for i, st in enumerate(r["steps"], 1):
        L.append(f"{i}. **{st['title']}** ({st['worker']}). {_text(st['detail'])}")
    if r.get("notes"):
        L += ["", "## Data notes", ""] + [f"- {_text(n)}" for n in r["notes"]]
    L += ["", "## Facts cited", ""] + [f"- **[{f['id']}]** {_text(f['text'])}" for f in r["facts"]]
    L += ["", "## Method and limits", "",
          "- Metrics: MASE scales errors by the in-sample seasonal naive error (below 1 beats it); sMAPE and MAPE are "
          "percentages; bias is forecast minus actual.",
          "- Intervals are conformal: from this model's own backtest errors, widened with √(steps ahead). Coverage is "
          "measured leave-one-window-out.",
          "- The ensemble's members are the top three non-baseline models on the same windows, so its score is slightly optimistic.",
          "- Driver regressions use actual driver values in the backtest; future drivers repeat last season unless a scenario changes them.",
          "", "---", "*Generated by M2Lab Studio. Forecasts are decision support: check them before you act.*"]
    return "\n".join(L)


def html_report(r: dict, files: dict, out: Path) -> str:
    """A self-contained HTML page (charts inline) for sharing or screen recording."""
    md = markdown(r, files)
    body = []
    table: list[str] = []

    def flush():
        if table:
            rows = [row.strip().strip("|").split("|") for row in table if not re.fullmatch(r"\|[-:| ]+\|", row.strip())]
            h = "".join(f"<th>{html.escape(c.strip())}</th>" for c in rows[0])
            def td(c):
                c = c.strip()
                num = re.fullmatch(r"[-+–\d.,% ]+|–", c) is not None
                return f"<td class='{'n' if num else 't'}'>{_inline(c)}</td>"
            b = "".join("<tr>" + "".join(td(c) for c in row) + "</tr>" for row in rows[1:])
            body.append(f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>")
            table.clear()

    for line in md.splitlines():
        if line.startswith("|"):
            table.append(line)
            continue
        flush()
        m = re.match(r"!\[[^\]]*\]\(([^)]+)\)", line)
        if m and (out / m.group(1)).exists():
            body.append(f'<figure>{(out / m.group(1)).read_text()}</figure>')
        elif line.startswith("# "):
            body.append(f"<h1>{html.escape(line[2:])}</h1>")
        elif line.startswith("## "):
            body.append(f"<h2>{html.escape(line[3:])}</h2>")
        elif line.startswith("> "):
            body.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
        elif line.startswith("- "):
            body.append(f"<li>{_inline(line[2:])}</li>")
        elif re.match(r"\d+\. ", line):
            body.append(f"<li>{_inline(line.split('. ', 1)[1])}</li>")
        elif line.strip() == "---":
            body.append("<hr>")
        elif line.strip():
            body.append(f"<p>{_inline(line)}</p>")
    flush()
    css = ("body{font:15px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;color:#1f2328;max-width:960px;margin:40px auto;padding:0 20px}"
           "h1{font-size:26px}h2{font-size:19px;margin-top:34px;border-bottom:1px solid #eee;padding-bottom:4px}"
           "table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}th,td{border-bottom:1px solid #eee;"
           "padding:6px 8px;text-align:left}td.n{text-align:right;font-variant-numeric:tabular-nums}"
           "figure{margin:16px 0;overflow-x:auto}svg{max-width:100%;height:auto}blockquote{background:#fff7ed;border-left:4px solid #d97706;"
           "margin:12px 0;padding:8px 14px}.fc{color:#2563eb;font-size:11px;vertical-align:super}")
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<title>{html.escape('Forecast: ' + str(r['plan']['target']))}</title><style>{css}</style></head><body>"
            + "\n".join(body) + "</body></html>")


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\*(.+?)\*", r"<em>\1</em>", s)
    s = re.sub(r"\[(FC\d+)\]", r'<span class="fc">\1</span>', s)
    return s


def write_excel(r: dict, path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    from ..outputs import _cell

    wb = Workbook()
    wb.remove(wb.active)
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1A1A2E")

    def sheet(title, columns, rows):
        ws = wb.create_sheet(title[:31])
        ws.append([_cell(c) for c in columns])
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
        for row in rows:
            ws.append([_cell(v) for v in row])
        for i, c in enumerate(columns, 1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = max(12, min(40, len(str(c)) + 4))

    fc = r["forecast"]
    lv = sorted(fc["intervals"], key=int)
    sheet("Forecast", ["Period", "Forecast"] + [f"{x}% low" for x in lv] + [f"{x}% high" for x in lv],
          [[lab, fc["values"][i]] + [fc["intervals"][x]["low"][i] for x in lv] + [fc["intervals"][x]["high"][i] for x in lv]
           for i, lab in enumerate(fc["labels"])])
    sheet("History", ["Period", "Actual", "Cleaned"],
          [[lab, r["history"][i], r["history_clean"][i]] for i, lab in enumerate(r["history_labels"])])
    bt = r["backtest"]
    sheet("Backtest", ["Rank", "Model", "Family", "MASE", "sMAPE %", "MAPE %", "MAE", "RMSE", "Bias", "80% coverage", "95% coverage"],
          [[i, bt["models"][k]["label"], bt["models"][k]["family"], bt["models"][k]["mase"], bt["models"][k].get("smape"),
            bt["models"][k].get("mape"), bt["models"][k]["mae"], bt["models"][k]["rmse"], bt["models"][k]["bias"],
            bt["models"][k].get("coverage_80"), bt["models"][k].get("coverage_95")] for i, k in enumerate(bt["ranking"], 1)])
    if r.get("scenarios"):
        ok = [s for s in r["scenarios"] if "forecast" in s]
        sheet("Scenarios", ["Period", "Baseline"] + [s["name"] for s in ok],
              [[lab, fc["values"][i]] + [s["forecast"][i] for s in ok] for i, lab in enumerate(fc["labels"])])
    if r.get("drivers"):
        sheet("Drivers", ["Driver", "Kind", "Coefficient", "95% low", "95% high", "Elasticity", "Lift %", "Clear effect"],
              [[d["driver"], d["kind"], d["coef"], d["low"], d["high"], d.get("elasticity"), d.get("lift_pct"), d["significant"]]
               for d in r["drivers"]])
    h = r.get("hierarchy")
    if h:
        sheet("Hierarchy", ["Series", "Level", "Model"] + fc["labels"],
              [[n, h["node_level"][i], h["per_node"][i]["label"]] + h["forecast"][i] for i, n in enumerate(h["nodes"])])
    an = r["profile"].get("anomalies") or []
    if an:
        sheet("Anomalies", ["Period", "Value", "Expected", "Difference %", "Robust z"],
              [[a["label"], a["value"], a["expected"], a.get("pct"), a["z"]] for a in an])
    sheet("Facts", ["ID", "Fact", "Source"], [[f["id"], f["text"], f["source"]] for f in r["facts"]])
    wb.save(path)
