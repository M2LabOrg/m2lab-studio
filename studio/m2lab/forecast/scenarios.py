"""What-if scenarios and driver effects.

A scenario is a list of plain changes, for example::

    "price +10%"            raise price by 10 % over the whole horizon
    "promo = 1 from 2026-03" run a promotion from March 2026
    "price -5% from 2026-06"
    "demand +3%"            a straight uplift on the forecast itself

Driver scenarios use the driver regression (trend + season + drivers) fitted on
all the history. Future driver values default to "same as last season", so
the baseline is the plan if nothing changes. Effects are reported as
elasticities ("1 % higher price → −1.2 % units") with 95 % confidence ranges.
"""

from __future__ import annotations

import re
from datetime import datetime

import numpy as np

from . import models as mdl
from .data import parse_date

_CHANGE = re.compile(
    r"^\s*(?P<col>[^=+\-*/]+?)\s*(?P<op>=|\+|-|\*|x)?\s*(?P<val>[-+]?\d+(?:\.\d+)?)\s*(?P<pct>%)?"
    r"(?:\s+(?:from|after|starting)\s+(?P<from>\S+))?\s*$", re.I)


class ScenarioError(ValueError):
    pass


def parse_change(text: str, columns: list[str], target: str) -> dict:
    """'price +10%' → {column, op, value, pct, from}. Column names match case-insensitively."""
    m = _CHANGE.match(text.replace("−", "-"))
    if not m:
        raise ScenarioError(f"Could not read '{text}'. Try 'price +10%' or 'promo = 1 from 2026-03'.")
    col = m.group("col").strip()
    lookup = {c.lower(): c for c in columns}
    aliases = {"demand": target, "sales": target, "forecast": target, "target": target, target.lower(): target}
    real = lookup.get(col.lower()) or aliases.get(col.lower())
    if not real:
        raise ScenarioError(f"'{col}' is not a driver column. Drivers: {', '.join(columns) or 'none'}.")
    op = (m.group("op") or "=").lower()
    val = float(m.group("val"))
    if op == "-":
        val = -val
    if op == "x":
        op = "*"
    start = parse_date(m.group("from")) if m.group("from") else None
    if m.group("from") and start is None:
        raise ScenarioError(f"Could not read the date '{m.group('from')}'.")
    return {"column": real, "op": "set" if op == "=" else ("scale" if op == "*" else "add"), "value": val,
            "pct": bool(m.group("pct")), "from": start, "text": text.strip()[:80]}


def apply_change(series: np.ndarray, dates: list[datetime], ch: dict) -> np.ndarray:
    out = series.copy()
    mask = np.array([ch["from"] is None or d >= ch["from"] for d in dates])
    if ch["op"] == "set":
        out[mask] = ch["value"]
    elif ch["op"] == "scale":
        out[mask] = out[mask] * ch["value"]
    elif ch["pct"]:
        out[mask] = out[mask] * (1 + ch["value"] / 100)
    else:
        out[mask] = out[mask] + ch["value"]
    return out


def future_drivers(X: np.ndarray, h: int, m: int) -> np.ndarray:
    """Baseline assumption: drivers repeat last season (or stay at their last value)."""
    if m > 1 and len(X) >= m:
        return np.vstack([X[len(X) - m + (i % m)] for i in range(h)])
    return np.repeat(X[-1:], h, axis=0)


def _is_binary(col: np.ndarray) -> bool:
    v = np.unique(np.round(col[~np.isnan(col)], 6))
    return len(v) <= 2 and set(v).issubset({0.0, 1.0})


def effects_model(y: np.ndarray, X: np.ndarray, names: list[str], m: int, panel=None, offset: int = 0) -> dict:
    """Multiplicative driver effects: log(target) on season, trend and drivers.

    Positive continuous drivers enter as log(x), so their coefficient is an
    elasticity (% change per 1 % change). 0/1 drivers enter as is, so
    exp(coef) − 1 is the lift when "on". With several series (a hierarchy),
    the model is a pooled panel regression with one fixed effect per series,
    which uses every product × region and avoids mixing price levels.
    """
    series: list[tuple[np.ndarray, np.ndarray]] = []
    if panel is not None and panel.bottom_drivers and len(panel.bottom) > 1:
        for key, yb in panel.bottom.items():
            dd = panel.bottom_drivers.get(key, {})
            if not all(n in dd for n in names):
                continue
            yy = yb[offset:]
            XX = np.column_stack([dd[n][offset:] for n in names])
            series.append((yy, XX))
        level = "panel"
    if not series:
        series, level = [(y, X)], "total"
    kinds = []
    for j in range(len(names)):
        col = np.concatenate([s[1][:, j] for s in series])
        col = col[~np.isnan(col)]
        kinds.append("binary" if _is_binary(col) else ("log" if len(col) and col.min() > 0 else "level"))
    rows_y, rows_X, rows_D, groups = [], [], [], []
    for g, (yy, XX) in enumerate(series):
        ok = ~np.isnan(yy) & (yy > 0) & ~np.isnan(XX).any(axis=1)
        if ok.sum() < 6:
            continue
        t = np.arange(len(yy))[ok]
        Xt = XX[ok].copy()
        for j, k in enumerate(kinds):
            if k == "log":
                Xt[:, j] = np.log(Xt[:, j])
        rows_y.append(np.log(yy[ok]))
        rows_X.append(Xt)
        rows_D.append(t)
        groups.append(np.full(ok.sum(), g))
    if not rows_y:
        return {"level": level, "effects": []}
    ly, XL, T, G = np.concatenate(rows_y), np.vstack(rows_X), np.concatenate(rows_D), np.concatenate(groups)
    cols = [T.astype(float)]
    if m > 1:
        if m <= 13:
            cols += [(T % m == k).astype(float) for k in range(1, m)]
        else:
            for k in range(1, 4):
                cols += [np.sin(2 * np.pi * k * T / m), np.cos(2 * np.pi * k * T / m)]
    ng = int(G.max()) + 1
    for g in range(ng):
        cols.append((G == g).astype(float))
    D = np.column_stack(cols + [XL])
    fit = _ols(ly, D)
    k0 = D.shape[1] - len(names)
    out = []
    for j, name in enumerate(names):
        b, se = float(fit["beta"][k0 + j]), float(fit["se"][k0 + j])
        lo, hi = b - 1.96 * se, b + 1.96 * se
        e = {"driver": name, "kind": kinds[j], "coef": b, "se": se, "low": lo, "high": hi,
             "binary": kinds[j] == "binary", "significant": bool(lo > 0 or hi < 0), "elasticity": None, "lift_pct": None}
        if kinds[j] == "log":
            e.update(elasticity=b, elasticity_low=lo, elasticity_high=hi)
        else:
            e.update(lift_pct=(np.exp(b) - 1) * 100, lift_low_pct=(np.exp(lo) - 1) * 100,
                     lift_high_pct=(np.exp(hi) - 1) * 100)
        out.append(e)
    return {"level": level, "series": ng, "observations": int(len(ly)), "r2": fit["r2"], "effects": out}


def _ols(y: np.ndarray, D: np.ndarray, ridge: float = 1e-8) -> dict:
    scale = np.maximum(np.abs(D).max(axis=0), 1e-12)
    Ds = D / scale
    A = Ds.T @ Ds + ridge * np.eye(Ds.shape[1])
    beta_s = np.linalg.solve(A, Ds.T @ y)
    resid = y - Ds @ beta_s
    dof = max(len(y) - Ds.shape[1], 1)
    sigma2 = float(resid @ resid / dof)
    se = np.sqrt(np.maximum(np.diag(sigma2 * np.linalg.inv(A)), 0)) / scale
    tss = float(np.sum((y - y.mean()) ** 2)) or 1.0
    return {"beta": beta_s / scale, "se": se, "r2": 1 - float(resid @ resid) / tss}


def promo_effect(y: np.ndarray, X: np.ndarray, names: list[str], m: int, panel=None, offset: int = 0) -> list[dict]:
    """Average effect of each 0/1 driver with CausalPFN (when enabled), on every series × period row."""
    from . import backends

    if not any(b.key == "causalpfn" for b in backends.enabled()):
        return []
    series = []
    if panel is not None and panel.bottom_drivers and len(panel.bottom) > 1:
        for g, (key, yb) in enumerate(panel.bottom.items()):
            dd = panel.bottom_drivers.get(key, {})
            if all(n in dd for n in names):
                series.append((g, yb[offset:], np.column_stack([dd[n][offset:] for n in names])))
    if not series:
        series = [(0, y, X)]
    ng = max(g for g, _, _ in series) + 1
    out = []
    for j, name in enumerate(names):
        col = np.concatenate([s[2][:, j] for s in series])
        if not _is_binary(col) or np.nanmin(col) == np.nanmax(col):
            continue
        rows_c, rows_t, rows_y = [], [], []
        for g, yy, XX in series:
            ok = ~np.isnan(yy) & ~np.isnan(XX).any(axis=1)
            t = np.arange(len(yy))[ok]
            onehot = np.zeros((ok.sum(), ng))
            onehot[:, g] = 1
            others = np.delete(XX[ok], j, axis=1)
            season = np.column_stack([np.sin(2 * np.pi * t / m), np.cos(2 * np.pi * t / m)]) if m > 1 else np.zeros((len(t), 0))
            rows_c.append(np.column_stack([t, season, onehot, others]))
            rows_t.append(XX[ok][:, j])
            rows_y.append(yy[ok])
        C, T, Y = np.vstack(rows_c), np.concatenate(rows_t), np.concatenate(rows_y)
        est = {"driver": name, "rows": int(len(Y)), "treated": int(T.sum())}
        try:
            est["causal_foundation"] = backends.causal_effect(C, T, Y)
        except Exception as exc:  # optional model: never fail the run
            est["causal_foundation"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        out.append(est)
    return out


def run_scenarios(y: np.ndarray, X: np.ndarray | None, names: list[str], dates_future: list[datetime], m: int,
                  baseline: np.ndarray, scenarios: list[dict], target: str, effects: dict | None = None) -> list[dict]:
    """Each scenario: {"name", "changes": ["price +10%", …]} → forecast per period vs baseline.

    Driver changes move the baseline forecast through the measured effects:
    forecast × exp(Σ coef × (new − base)), on log scale for elasticity drivers.
    """
    out = []
    h = len(dates_future)
    eff = {e["driver"]: e for e in (effects or {}).get("effects", [])}
    Xf0 = future_drivers(X, h, m) if X is not None and X.size else None
    for sc in scenarios[:6]:
        name = str(sc.get("name") or "Scenario")[:60]
        try:
            changes = [parse_change(c, names, target) for c in (sc.get("changes") or [])[:8]]
        except ScenarioError as exc:
            out.append({"name": name, "error": str(exc)})
            continue
        fc = baseline.copy()
        drv_changes = [c for c in changes if c["column"] != target]
        if drv_changes:
            if Xf0 is None or not eff:
                out.append({"name": name, "error": "Driver scenarios need driver columns in the data."})
                continue
            Xf = Xf0.copy()
            for c in drv_changes:
                j = names.index(c["column"])
                Xf[:, j] = apply_change(Xf[:, j], dates_future, c)
            logm = np.zeros(h)
            for j, n in enumerate(names):
                e = eff.get(n)
                if e is None:
                    continue
                if e["kind"] == "log":
                    new, base = np.maximum(Xf[:, j], 1e-12), np.maximum(Xf0[:, j], 1e-12)
                    logm += e["coef"] * (np.log(new) - np.log(base))
                else:
                    logm += e["coef"] * (Xf[:, j] - Xf0[:, j])
            fc = fc * np.exp(logm)
        for c in changes:
            if c["column"] == target:
                fc = apply_change(fc, dates_future, c)
        diff = fc - baseline
        out.append({"name": name, "changes": [c["text"] for c in changes], "forecast": fc.tolist(),
                    "total": float(fc.sum()), "baseline_total": float(baseline.sum()),
                    "difference": float(diff.sum()),
                    "difference_pct": float(diff.sum() / baseline.sum() * 100) if abs(baseline.sum()) > 1e-9 else None})
    return out
