"""Rolling-origin backtests, error metrics and model-agnostic intervals.

Backtest ("time series cross-validation"): pretend it is an earlier date, fit
on the history up to then, forecast the next ``h`` periods, compare with what
really happened, and repeat for several origins::

    window 1  [train··········][test]
    window 2  [train··············][test]
    window 3  [train··················][test]

Metrics (lower is better unless noted):

* **MAE**    mean absolute error, in the data's units
* **RMSE**   root mean squared error, punishes big misses
* **MAPE**   mean absolute percentage error (skips zero actuals)
* **sMAPE**  symmetric MAPE, 0–200 %
* **MASE**   MAE divided by the in-sample error of the seasonal naive
             forecast. Below 1 means better than "same as last season".
* **Bias**   mean error (forecast − actual). Positive means over-forecasting.
* **Coverage** share of actuals inside the 80 % / 95 % intervals (should be
             close to 80 % / 95 %).

Intervals are *conformal*: built from the model's own backtest errors, scaled
by √(step), so they are honest about how wrong this model has been on this
series, whatever the model is. Coverage is measured leave-one-window-out.
"""

from __future__ import annotations

import math
import time
import traceback
from typing import Callable

import numpy as np

from .models import ModelSpec


def mase_scale(train: np.ndarray, m: int) -> float:
    lag = m if m > 1 and len(train) > m else 1
    d = np.abs(train[lag:] - train[:-lag])
    s = float(np.mean(d)) if len(d) else 0.0
    if s <= 1e-12:
        d1 = np.abs(np.diff(train))
        s = float(np.mean(d1)) if len(d1) and np.mean(d1) > 1e-12 else max(float(np.mean(np.abs(train))), 1e-9)
    return s


def metrics(actual: np.ndarray, fc: np.ndarray, scale: float) -> dict:
    e = fc - actual
    ae = np.abs(e)
    nz = np.abs(actual) > 1e-12
    den = np.abs(actual) + np.abs(fc)
    return {
        "mae": float(ae.mean()),
        "rmse": float(np.sqrt(np.mean(e * e))),
        "mape": float(np.mean(ae[nz] / np.abs(actual[nz])) * 100) if nz.any() else None,
        "smape": float(np.mean(np.where(den > 0, 2 * ae / np.where(den > 0, den, 1), 0)) * 100),
        "mase": float(ae.mean() / scale),
        "bias": float(e.mean()),
    }


def origins(n: int, h: int, windows: int, step: int, min_train: int) -> list[int]:
    """Training lengths for each window, oldest first. Fewer windows if history is short."""
    out = [n - h - k * step for k in range(windows)][::-1]
    return [o for o in out if o >= min_train]


def run_backtest(y: np.ndarray, m: int, h: int, specs: dict[str, ModelSpec], windows: int = 4, step: int | None = None,
                 X: np.ndarray | None = None, on_progress: Callable[[str, dict], None] | None = None) -> dict:
    """Score every model on the same windows. Returns per-model metrics, forecasts and errors."""
    y = np.asarray(y, dtype=float)
    n = len(y)
    step = step or h
    min_train = max(2 * m if m > 1 else 8, 8)
    orig = origins(n, h, windows, step, min_train)
    if not orig:
        raise ValueError(f"Not enough history: {n} periods, need at least {min_train + h} for a horizon of {h}.")
    results: dict[str, dict] = {}
    for key, spec in specs.items():
        t0 = time.time()
        per_window, errors, fcs, failed = [], [], [], None
        if on_progress:
            on_progress("model", {"model": key, "label": spec.label})
        for o in orig:
            train, test = y[:o], y[o:o + h]
            if not spec.can_fit(len(train), m, X is not None):
                failed = "not enough history" if not spec.uses_drivers or X is not None else "needs driver columns"
                break
            Xtr = X[:o] if X is not None else None
            Xte = X[o:o + h] if X is not None else None
            try:
                with np.errstate(all="ignore"):
                    fc = np.asarray(spec.fn(train, len(test), m, Xtr, Xte), dtype=float)[:len(test)]
                if not np.all(np.isfinite(fc)):
                    raise ValueError("non-finite forecast")
            except Exception as exc:  # one bad model never stops the comparison
                failed = f"{type(exc).__name__}: {str(exc)[:120]}"
                if on_progress:
                    on_progress("model_error", {"model": key, "error": failed, "trace": traceback.format_exc()[-400:]})
                break
            per_window.append(metrics(test, fc, mase_scale(train, m)) | {"origin": o})
            errors.append(fc - test)
            fcs.append(fc)
        if failed or not per_window:
            results[key] = {"label": spec.label, "family": spec.family, "skipped": failed or "no windows"}
            continue
        agg = {k: _mean([w[k] for w in per_window]) for k in ("mae", "rmse", "mape", "smape", "mase", "bias")}
        cov = coverage(errors)
        results[key] = {"label": spec.label, "family": spec.family, **agg, **cov,
                        "windows": per_window, "errors": [e.tolist() for e in errors],
                        "forecasts": [f.tolist() for f in fcs], "seconds": round(time.time() - t0, 2)}
    scored = {k: r for k, r in results.items() if "mase" in r}
    ranking = sorted(scored, key=lambda k: (scored[k]["mase"], scored[k]["rmse"]))
    return {"origins": orig, "horizon": h, "step": step, "season_length": m, "models": results, "ranking": ranking}


def _mean(xs):
    xs = [x for x in xs if x is not None and math.isfinite(x)]
    return float(np.mean(xs)) if xs else None


# ── conformal intervals ───────────────────────────────────────────────────
def _scaled(errors: list[np.ndarray]) -> np.ndarray:
    out = []
    for e in errors:
        e = np.asarray(e, dtype=float)
        out.append(np.abs(e) / np.sqrt(np.arange(1, len(e) + 1)))
    return np.concatenate(out) if out else np.array([])


def _q(scores: np.ndarray, level: float) -> float:
    if not len(scores):
        return float("nan")
    k = min(len(scores), math.ceil((len(scores) + 1) * level / 100))  # finite-sample conformal quantile
    return float(np.sort(scores)[k - 1])


def interval_widths(errors: list, h: int, levels=(80, 95)) -> dict[int, np.ndarray]:
    s = _scaled([np.asarray(e) for e in errors])
    root = np.sqrt(np.arange(1, h + 1))
    return {lv: _q(s, lv) * root for lv in levels}


def coverage(errors: list[np.ndarray], levels=(80, 95)) -> dict:
    """Leave-one-window-out coverage: intervals for window j come from the other windows."""
    if len(errors) < 2:
        return {}
    out = {}
    for lv in levels:
        inside, total, widths = 0, 0, []
        for j, e in enumerate(errors):
            others = [x for i, x in enumerate(errors) if i != j]
            w = _q(_scaled(others), lv) * np.sqrt(np.arange(1, len(e) + 1))
            inside += int(np.sum(np.abs(e) <= w))
            total += len(e)
            widths.append(float(np.mean(2 * w)))
        out[f"coverage_{lv}"] = inside / total * 100 if total else None
        out[f"width_{lv}"] = float(np.mean(widths))
    return out


def ensemble_backtest(bt: dict, keys: list[str]) -> dict | None:
    """Median of the given models' backtest forecasts, scored on the same windows."""
    rs = [bt["models"][k] for k in keys if "forecasts" in bt["models"].get(k, {})]
    if len(rs) < 2:
        return None
    errors, per_window, fcs = [], [], []
    for j, w in enumerate(rs[0]["windows"]):
        actual = np.asarray(rs[0]["forecasts"][j]) - np.asarray(rs[0]["errors"][j])
        fc = np.median(np.vstack([np.asarray(r["forecasts"][j]) for r in rs]), axis=0)
        scale = w["mae"] / w["mase"] if w["mase"] else 1.0
        per_window.append(metrics(actual, fc, scale) | {"origin": w["origin"]})
        errors.append(fc - actual)
        fcs.append(fc)
    agg = {k: _mean([w[k] for w in per_window]) for k in ("mae", "rmse", "mape", "smape", "mase", "bias")}
    return {"label": "Ensemble (median of " + ", ".join(r["label"] for r in rs) + ")", "family": "ensemble",
            "members": [k for k in keys if "forecasts" in bt["models"].get(k, {})], **agg, **coverage(errors),
            "windows": per_window, "errors": [e.tolist() for e in errors], "forecasts": [f.tolist() for f in fcs]}
