"""Plain-language explanations that cite their numbers.

The harness turns its results into numbered *facts* (``[FC3]``: "Holt-Winters
beat the seasonal naive by 38 % over 4 backtest windows"). The summary cites
those IDs. A language model may rewrite the summary for a busy planner, but
only through the policy gateway, only from the facts (never the raw data),
and the rewrite is rejected if it cites unknown facts or uses numbers that
are not in them. Then the deterministic summary is kept.
"""

from __future__ import annotations

import re

_NUM = re.compile(r"-?\d+(?:[.,]\d+)?")


def _n(v: float | None, pct: bool = False, digits: int = 0) -> str:
    if v is None:
        return "n/a"
    if pct:
        return f"{v:+.{digits}f}%"
    a = abs(v)
    if a >= 1e6:
        return f"{v / 1e6:.2f}M"
    if a >= 1e4:
        return f"{v:,.0f}"
    if a >= 100:
        return f"{v:,.0f}"
    return f"{v:.2f}" if a < 10 else f"{v:.1f}"


class Facts:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, text: str, source: str, **data) -> str:
        fid = f"FC{len(self.items) + 1}"
        self.items.append({"id": fid, "text": text, "source": source, **data})
        return fid


def build_facts(r: dict) -> tuple[list[dict], str]:
    """Facts and a deterministic summary from a harness result."""
    F = Facts()
    p, prof, target = r["plan"], r["profile"], r["plan"]["target"]
    freq_label = r["frequency_label"]
    f_data = F.add(f"The data has {prof['length']} {freq_label} periods of {target} from {r['history_labels'][0]} "
                   f"to {r['history_labels'][-1]}" + (f", with {prof['missing']} missing period(s) filled" if prof["missing"] else "")
                   + ".", "profile")
    f_trend = None
    if prof.get("growth_per_year_pct") is not None:
        f_trend = F.add(f"The long-run trend is {_n(prof['growth_per_year_pct'], pct=True, digits=1)} per year.", "profile")
    f_season = None
    if prof.get("seasonal_strength", 0) >= 0.3 and r.get("season_peak_label"):
        f_season = F.add(f"Seasonality is {'strong' if prof['seasonal_strength'] >= 0.6 else 'moderate'} "
                         f"(strength {prof['seasonal_strength']:.2f}): highest in {r['season_peak_label']}, lowest in "
                         f"{r['season_trough_label']}, a swing of about {prof.get('season_amplitude_pct') or 0:.0f}% of the average level.",
                         "profile")
    f_anom = None
    an = prof.get("anomalies") or []
    if an:
        worst = max(an, key=lambda a: abs(a["z"]))
        f_anom = F.add(f"{len(an)} anomal{'y was' if len(an) == 1 else 'ies were'} found; the largest is "
                       f"{worst['label']} ({_n(worst['value'])} vs about {_n(worst['expected'])} expected"
                       + (f", {_n(worst['pct'], pct=True)}" if worst.get("pct") is not None else "") + ").",
                       "profile", anomalies=[a["label"] for a in an])
    best = r["best"]
    bt = r["backtest"]["models"]
    b = bt[best]
    snaive = bt.get("seasonal_naive") if "mase" in bt.get("seasonal_naive", {}) else bt.get("naive")
    f_best = F.add(f"{b['label']} was the most accurate of {len(r['backtest']['ranking'])} models over "
                   f"{len(r['backtest']['origins'])} backtest windows: MASE {b['mase']:.2f}, MAPE "
                   f"{_n(b.get('mape'))}%, mean absolute error {_n(b['mae'])}.", "backtest", model=best)
    f_skill = None
    if snaive and snaive is not b and snaive.get("mase"):
        skill = (1 - b["mase"] / snaive["mase"]) * 100
        f_skill = F.add(f"That is {abs(skill):.0f}% {'more' if skill >= 0 else 'less'} accurate than the "
                        f"{snaive['label'].lower()} benchmark (MASE {snaive['mase']:.2f}).", "backtest", skill_pct=skill)
    f_cov = None
    if b.get("coverage_80") is not None:
        f_cov = F.add(f"In the backtest, {b['coverage_80']:.0f}% of actual values fell inside the 80% range and "
                      f"{b.get('coverage_95', 0):.0f}% inside the 95% range.", "backtest")
    f_bias = None
    if b.get("bias") is not None and b.get("mae"):
        rel = b["bias"] / b["mae"]
        if abs(rel) >= 0.5:
            f_bias = F.add(f"The model tended to {'over' if rel > 0 else 'under'}-forecast in the backtest "
                           f"(average error {_n(b['bias'])}).", "backtest")
    fc = r["forecast"]
    f_fc = F.add(f"Over the next {len(fc['values'])} periods ({fc['labels'][0]} to {fc['labels'][-1]}) the forecast "
                 f"totals {_n(sum(fc['values']))}, {_n(fc['change_vs_last_pct'], pct=True, digits=1)} versus the same "
                 f"number of periods just before.", "forecast")
    f_drv, drv_phr = [], []
    for d in r.get("drivers", []):
        if d.get("elasticity") is not None:
            drv_phr.append(f"{d['driver']} elasticity is {d['elasticity']:+.2f}")
            f_drv.append(F.add(f"{d['driver']}: a 1% increase moves {target} by {d['elasticity']:+.2f}% "
                               f"(95% range {d['elasticity_low']:+.2f} to {d['elasticity_high']:+.2f})"
                               + ("" if d["significant"] else ", not clearly different from zero") + ".", "drivers"))
        elif d.get("lift_pct") is not None:
            drv_phr.append(f"{d['driver']} {'adds' if d['lift_pct'] >= 0 else 'changes it by'} {d['lift_pct']:+.1f}%"
                           + (" when on" if d["binary"] else " per unit"))
            what = f"Periods with {d['driver']} on" if d["binary"] else f"Each extra unit of {d['driver']}"
            f_drv.append(F.add(f"{what} change {target} by {d['lift_pct']:+.1f}% (95% range "
                               f"{d['lift_low_pct']:+.1f} to {d['lift_high_pct']:+.1f}), after trend and season"
                               + ("" if d["significant"] else ", not clearly different from zero") + ".", "drivers"))
    for e in r.get("causal", []):
        cf = e.get("causal_foundation") or {}
        if "ate" in cf:
            drv_phr.append(f"CausalPFN puts the effect of {e['driver']} at {_n(cf['ate'])} per period")
            f_drv.append(F.add(f"CausalPFN estimates the average effect of {e['driver']} at {_n(cf['ate'])} "
                               f"{target} per period.", "causal"))
    f_sc, sc_phr = [], []
    for s in r.get("scenarios", []):
        if "difference" in s:
            sc_phr.append(f"'{s['name']}' gives {_n(s['difference_pct'], pct=True, digits=1)}")
            f_sc.append(F.add(f"Scenario '{s['name']}': {_n(s['total'])} in total, "
                              f"{_n(s['difference_pct'], pct=True, digits=1)} versus the baseline.", "scenario"))
    f_h = None
    h = r.get("hierarchy")
    if h:
        f_h = F.add(f"The {len(h['nodes'])} series in the hierarchy ({' → '.join(reversed(h['levels']))}) were reconciled "
                    f"with {h['method'].replace('_', ' ')}, so every level adds up exactly.", "hierarchy")
    for w in r.get("licence_warnings", []):
        F.add(w, "licence")

    # deterministic summary
    parts = [f"The forecast for {target} is driven by "]
    drivers = []
    if f_trend:
        drivers.append(f"a {_n(prof['growth_per_year_pct'], pct=True, digits=1)} yearly trend [{f_trend}]")
    if f_season:
        drivers.append(f"seasonality peaking in {r['season_peak_label']} [{f_season}]")
    parts[0] += (" and ".join(drivers) if drivers else "its recent level") + f", learned from {prof['length']} periods [{f_data}]."
    s2 = f"{b['label']} was chosen because it was the most accurate in the backtest [{f_best}]"
    s2 += f" and beats the simple benchmark [{f_skill}]." if f_skill else "."
    parts.append(s2)
    parts.append(f"The next {len(fc['values'])} periods total {_n(sum(fc['values']))} [{f_fc}]"
                 + (f"; the ranges are calibrated on past errors [{f_cov}]." if f_cov else "."))
    if f_drv:
        parts.append("What moves it: " + "; ".join(f"{p} [{x}]" for p, x in list(zip(drv_phr, f_drv))[:3]) + ".")
    if f_sc:
        parts.append("What-if versus the baseline: " + "; ".join(f"{p} [{x}]" for p, x in list(zip(sc_phr, f_sc))[:3]) + ".")
    if f_anom:
        parts.append(f"Check the flagged anomalies before relying on the forecast [{f_anom}].")
    if f_bias:
        parts.append(f"Note the backtest bias [{f_bias}].")
    if f_h:
        parts.append(f"Every level of the hierarchy adds up [{f_h}].")
    return F.items, " ".join(parts)


def _norm(x: str) -> str:
    try:
        return f"{abs(float(x.replace(',', ''))):g}"
    except ValueError:
        return x


def validate_rewrite(text: str, facts: list[dict]) -> tuple[bool, str]:
    ids = {f["id"] for f in facts}
    cited = set(re.findall(r"\[(FC\d+)\]", text))
    if not cited:
        return False, "cites no facts"
    if cited - ids:
        return False, f"cites unknown facts {sorted(cited - ids)}"
    allowed = set()
    for f in facts:
        for x in _NUM.findall(f["text"]):
            allowed.add(_norm(x))
    for fid in ids:
        allowed.add(fid[2:])
    for x in _NUM.findall(re.sub(r"\[FC\d+\]", "", text)):
        norm = _norm(x)
        if norm not in allowed and not (norm.isdigit() and int(norm) <= 12):
            return False, f"uses a number not in the facts ({x})"
    return True, "ok"


EXPLAIN_PROMPT = """You explain a business forecast to a busy planner (think Anaplan or finance user).
Write 3 to 5 short sentences in plain language: what the forecast says, what drives it, how much to trust it,
and what to check. Use ONLY the numbered facts below. Cite every sentence with fact IDs like [FC3].
Do not add any number that is not in the facts. No headings, no bullet points.

Facts:
{facts}"""


def explain_with_model(facts: list[dict], settings, policy: dict, job_id: str = "", on_event=None) -> tuple[str | None, str]:
    """Rewrite the summary with the configured model through the policy gateway.

    Returns (text or None, note). Only the facts are sent, never the data rows.
    """
    from .. import policy as pol

    if not settings.agent_enabled:
        return None, "no model connected"
    decision = pol.decide(policy, settings.provider, settings.model)
    if not decision.allowed:
        pol.audit({"job": job_id, "provider": settings.provider, "model": settings.model, "blocked": True,
                   "reason": decision.reason, "purpose": "forecast-explain"}, policy)
        return None, f"blocked by policy: {decision.reason}"
    from ..llm import make_model

    body, counts = pol.redact_text("\n".join(f"[{f['id']}] {f['text']}" for f in facts), policy)
    budget = pol.Budget(policy)
    budget.before_call()
    model = make_model(settings, policy, max_tokens=500)
    try:
        msg = model.invoke(EXPLAIN_PROMPT.format(facts=body))
    except Exception as exc:
        pol.audit({"job": job_id, "provider": settings.provider, "model": settings.model, "purpose": "forecast-explain",
                   "chars_sent": len(body), "error": type(exc).__name__}, policy)
        return None, f"model error: {type(exc).__name__}"
    usage = getattr(msg, "usage_metadata", None) or {}
    budget.after_call(usage.get("input_tokens", 0), usage.get("output_tokens", 0))
    pol.audit({"job": job_id, "provider": settings.provider, "model": settings.model, "purpose": "forecast-explain",
               "chars_sent": len(body), "redactions": counts, "input_tokens": usage.get("input_tokens"),
               "output_tokens": usage.get("output_tokens"), "blocked": False}, policy)
    text = str(getattr(msg, "content", "") or "").strip()[:2000]
    ok, why = validate_rewrite(text, facts)
    if on_event:
        on_event("explain", "Model explanation " + ("accepted" if ok else f"rejected ({why})"), {})
    return (text if ok else None), why
