"""The forecasting harness: one call from a file and a plan to a cited forecast.

    profile → clean → backtest every model → pick (or ensemble) → forecast with
    intervals → reconcile the hierarchy → driver effects → what-if scenarios →
    explain → charts, report, Excel, JSON

Each stage reports progress through ``on_event(kind, title, detail)`` so the
UI (and the CLI) can show the work as it happens.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

import numpy as np

from . import backends, backtest as btm, data, explain, hierarchy, models, plan as planm, profile as prof, scenarios as scm

Event = Callable[[str, str, dict], None]
HIER_MODELS = ["naive", "seasonal_naive", "hw_add", "hw_mul", "theta", "comb", "auto_ets"]


def _noop(kind: str, title: str, detail: dict | None = None) -> None:
    pass


def season_label(d, freq: str) -> str:
    if freq == "M":
        return d.strftime("%B")
    if freq == "Q":
        return f"Q{(d.month - 1) // 3 + 1}"
    if freq == "W":
        return f"week {int(d.strftime('%V'))}"
    if freq == "D":
        return d.strftime("%A")
    if freq == "H":
        return f"{d.hour:02d}:00"
    return str(d.year)


def plan_for(path: Path, hints: dict | None = None) -> tuple[dict, data.Table, data.Schema]:
    table, schema = data.detect_file(path)
    if schema.date_column is None or not schema.numeric:
        raise data.DataError(schema.reason or "No dated numeric data found.")
    return planm.propose(table, schema, Path(path).name, hints), table, schema


def run(path: Path, plan: dict | None = None, out_dir: Path | None = None, on_event: Event | None = None,
        settings=None, policy: dict | None = None, use_model: bool = False, job_id: str = "") -> dict:
    ev = on_event or _noop
    t_start = time.time()
    path = Path(path)
    tables = data.read_tables(path)
    if plan and plan.get("sheet"):
        table = next((t for t in tables if t.name == plan["sheet"]), tables[0])
        schema = data.detect(table)
    else:
        table, schema = data.detect_file(path)
    if schema.date_column is None:
        raise data.DataError(schema.reason)
    plan = planm.normalize(plan, table.columns, schema.numeric) if plan else planm.propose(table, schema, path.name)
    if plan.get("date_column") and plan["date_column"] in table.columns:
        schema.date_column = plan["date_column"]
    ev("forecast_plan", "Forecast plan", {"plan": plan, "steps": planm.describe(plan)})

    # 1. profile and clean
    ev("stage", "Profiling the data", {"stage": "profile"})
    panel = data.build_panel(table, schema, plan["target"], plan["drivers"], plan["hierarchy"], plan["frequency"])
    m = plan["season_length"]
    y_raw, off = prof.trim(panel.total)
    dates = panel.dates[off:]
    labels = [data.fmt_date(d, panel.freq) for d in dates]
    p = prof.profile(y_raw, m, data.FREQS[panel.freq][2])
    if not p.get("usable"):
        raise data.DataError("Too few values to forecast.")
    for a in p.get("anomalies", []):
        a["label"] = labels[a["index"]]
    y, clean_notes = prof.clean(y_raw, m, plan["clean"]["fix_anomalies"])
    notes = panel.notes + clean_notes
    X, names = None, []
    if plan["drivers"]:
        cols = []
        for d in plan["drivers"]:
            arr = panel.drivers.get(d)
            if arr is None or np.isnan(arr[off:]).all():
                notes.append(f"Driver '{d}' has no values and was left out.")
                continue
            cols.append(prof.interpolate(arr[off:]))
            names.append(d)
        X = np.column_stack(cols) if cols else None
    ev("profile", f"{len(y)} {data.FREQS[panel.freq][0]} periods, {len(p.get('anomalies', []))} anomalies, "
                  f"seasonality {p.get('seasonal_strength', 0):.2f}", {"profile": {k: v for k, v in p.items() if k != "anomalies"},
                                                                       "anomalies": p.get("anomalies", [])})

    # 2. backtest
    h = min(plan["horizon"], max(1, len(y) // 3))
    if h != plan["horizon"]:
        notes.append(f"Horizon shortened to {h} periods: there is not enough history for {plan['horizon']}.")
    specs = models.available(plan["models"])
    ev("stage", f"Backtesting {len(specs)} models on {plan['windows']} windows", {"stage": "backtest"})

    def progress(kind, d):
        if kind == "model":
            ev("model", f"Testing {d['label']}", d)
        elif kind == "model_error":
            ev("warning", f"{d['model']} failed: {d['error']}", d)

    bt = btm.run_backtest(y, m, h, specs, plan["windows"], X=X, on_progress=progress)
    if plan["ensemble"]:
        top = [k for k in bt["ranking"] if specs[k].family != "baseline"][:3]
        ens = btm.ensemble_backtest(bt, top)
        if ens:
            bt["models"]["ensemble"] = ens
            bt["ranking"] = sorted(bt["ranking"] + ["ensemble"], key=lambda k: (bt["models"][k]["mase"], bt["models"][k]["rmse"]))
    if not bt["ranking"]:  # every model failed: say so plainly instead of "list index out of range"
        raise data.DataError("none of the models could be tested on this history (it may be too short or too gappy)")
    best = bt["ranking"][0]
    for k in bt["ranking"][:5]:
        r = bt["models"][k]
        ev("score", f"{r['label']}: MASE {r['mase']:.2f}", {"model": k, "mase": r["mase"], "mape": r.get("mape")})
    ev("select", f"Best: {bt['models'][best]['label']}", {"model": best})

    # 3. forecast
    ev("stage", f"Forecasting {h} periods", {"stage": "forecast"})
    Xf = scm.future_drivers(X, h, m) if X is not None else None
    future_dates = [data.step(dates[-1], panel.freq, i) for i in range(1, h + 1)]
    future_labels = [data.fmt_date(d, panel.freq) for d in future_dates]

    def fit_full(key):
        with np.errstate(all="ignore"):
            return np.asarray(specs[key].fn(y, h, m, X, Xf), dtype=float)[:h]

    if best == "ensemble":
        fc = np.median(np.vstack([fit_full(k) for k in bt["models"]["ensemble"]["members"]]), axis=0)
    else:
        fc = fit_full(best)
    widths = btm.interval_widths(bt["models"][best]["errors"], h, plan["levels"])
    nonneg = bool((y >= 0).all())
    bands = {}
    for lv, w in widths.items():
        lo, hi = fc - w, fc + w
        if nonneg:
            lo = np.maximum(lo, 0)
        bands[lv] = (lo.tolist(), hi.tolist())
    if nonneg:
        fc = np.maximum(fc, 0)
    prev = y[-h:] if len(y) >= h else y
    change = (fc.sum() / prev.sum() - 1) * 100 if abs(prev.sum()) > 1e-9 and len(prev) == h else None

    # 4. drivers, causal effects, scenarios
    drivers_out, causal_out, scen_out, effects = [], [], [], None
    if X is not None:
        ev("stage", "Measuring driver effects", {"stage": "drivers"})
        effects = scm.effects_model(y, X, names, m, panel, off)
        drivers_out = effects["effects"]
        for d in drivers_out:
            what = (f"{d['elasticity']:+.2f}% per +1%" if d.get("elasticity") is not None
                    else f"{d['lift_pct']:+.1f}% when on" if d["binary"] else f"{d['lift_pct']:+.1f}% per unit")
            ev("driver", f"{d['driver']}: {what}", {"driver": d["driver"]})
        causal_out = scm.promo_effect(y, X, names, m, panel, off)
    if plan["scenarios"]:
        ev("stage", f"Running {len(plan['scenarios'])} what-if scenario(s)", {"stage": "scenarios"})
        scen_out = scm.run_scenarios(y, X, names, future_dates, m, fc, plan["scenarios"], plan["target"], effects)
        for s in scen_out:
            if "error" in s:
                ev("warning", f"Scenario '{s['name']}': {s['error']}", {})
            else:
                ev("scenario", f"{s['name']}: {s['difference_pct']:+.1f}% vs baseline", {"name": s["name"]})

    # 5. hierarchy
    hier = None
    if plan["hierarchy"] and len(panel.bottom) > 1:
        ev("stage", f"Reconciling {len(panel.bottom)} series across {' → '.join(plan['hierarchy'])}", {"stage": "hierarchy"})
        hspecs = models.available([k for k in HIER_MODELS if k in plan["models"] or k in ("naive", "seasonal_naive")])
        hpanel = panel
        if off:
            hpanel = data.Panel(panel.dates[off:], panel.freq, panel.target, panel.total[off:], {}, panel.hierarchy,
                                {k: v[off:] for k, v in panel.bottom.items()})
        try:
            hier = hierarchy.run(hpanel, h, plan["windows"], hspecs, plan["reconciliation"],
                                 on_progress=lambda k, d: ev("node", f"Series {d['i']}/{d['of']}: {d['node']}", d))
            ev("hierarchy", f"Reconciled with {hier['method']} (coherent: {hier['coherent']})", {"method": hier["method"]})
        except Exception as exc:
            notes.append(f"Hierarchy skipped: {type(exc).__name__}: {str(exc)[:160]}")
            ev("warning", "Hierarchy could not be reconciled", {"error": str(exc)[:200]})

    # 6. explain
    peak_label = trough_label = None
    if p.get("season_peak") is not None:
        peak_label = season_label(dates[p["season_peak"]], panel.freq)
        trough_label = season_label(dates[p["season_trough"]], panel.freq)
    licence_warnings = [f"{b.label} weights are licensed '{b.weights_licence}'. Do not use these results commercially "
                        f"without a licence from the model's owner." for b in backends.enabled() if not b.commercial_ok
                        and any(k == f"fm_{b.key}" for k in specs)]
    result = {
        "file": path.name, "sheet": table.name, "plan": plan, "steps": planm.describe(plan), "notes": notes,
        "frequency": panel.freq, "frequency_label": data.FREQS[panel.freq][0], "season_length": m,
        "history_labels": labels, "history": [None if np.isnan(v) else float(v) for v in y_raw], "history_clean": y.tolist(),
        "profile": p, "season_peak_label": peak_label, "season_trough_label": trough_label,
        "backtest": bt, "best": best,
        "forecast": {"labels": future_labels, "values": fc.tolist(),
                     "intervals": {str(lv): {"low": b[0], "high": b[1]} for lv, b in bands.items()},
                     "change_vs_last_pct": change, "model": best, "model_label": bt["models"][best]["label"]},
        "drivers": drivers_out, "effects_model": {k: v for k, v in (effects or {}).items() if k != "effects"},
        "causal": causal_out, "scenarios": scen_out, "hierarchy": hier,
        "licence_warnings": licence_warnings,
        "backends": [b for b in backends.status() if b["state"] != "off"],
        "seconds": None,
    }
    ev("stage", "Explaining the forecast", {"stage": "explain"})
    facts, summary = explain.build_facts(result)
    result["facts"], result["summary"], result["summary_by"] = facts, summary, "harness"
    if use_model and plan["explain"] and settings is not None:
        text, why = explain.explain_with_model(facts, settings, policy or {}, job_id, ev)
        if text:
            result["summary"], result["summary_by"] = text, "model (checked against the facts)"
        else:
            result["summary_note"] = f"Model explanation not used: {why}."
    result["seconds"] = round(time.time() - t_start, 1)
    if out_dir:
        from .report import write_all

        result["outputs"] = write_all(result, Path(out_dir))
        ev("outputs", "Wrote report, charts, Excel and JSON", {"outputs": result["outputs"]})
    return result


def slim(result: dict) -> dict:
    """Result without the bulky per-window arrays (for ledgers, JSON and the agent)."""
    r = json.loads(json.dumps(result, default=str))
    for m in r.get("backtest", {}).get("models", {}).values():
        for k in ("errors", "forecasts"):
            m.pop(k, None)
    if r.get("hierarchy"):
        r["hierarchy"].pop("history", None)
    return r
