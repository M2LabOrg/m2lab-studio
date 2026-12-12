"""Forecasting models behind one small interface.

Every model is a function ``f(y, h, m, X=None, X_future=None) -> np.ndarray``
that returns ``h`` point forecasts. ``y`` has no gaps (the harness cleans it),
``m`` is the season length, and ``X`` / ``X_future`` are optional driver
columns (price, promotion, …) for models that use them.

* **Baselines** (always on, numpy only): naive, seasonal naive, drift, moving
  average. Every serious forecast must beat them, so they are always scored.
* **Statistical** (numpy only): exponential smoothing (SES, damped Holt,
  Holt-Winters additive and multiplicative), Theta, and the M4 "Comb"
  benchmark.
* **Drivers**: a regression on trend, season and driver columns. It powers
  what-if scenarios and the "what moves the forecast" explanation.
* **statsforecast** (optional, Apache-2.0): AutoETS, AutoARIMA, AutoTheta.
* **Foundation models** (optional, see ``backends.py``).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Callable

import numpy as np


@dataclass
class ModelSpec:
    key: str
    label: str
    family: str            # baseline | statistical | drivers | statsforecast | foundation
    fn: Callable
    min_seasons: float = 0  # needs at least this many full seasons of history
    min_length: int = 3
    uses_drivers: bool = False
    about: str = ""
    licence: str = "Apache-2.0 (M2Lab Studio)"

    def can_fit(self, n: int, m: int, has_drivers: bool = False) -> bool:
        if self.uses_drivers and not has_drivers:
            return False
        need = max(self.min_length, int(np.ceil(self.min_seasons * m)) if m > 1 else self.min_length)
        if self.min_seasons and m <= 1:
            return False
        return n >= need


# ── baselines ──────────────────────────────────────────────────────────────
def naive(y, h, m, X=None, Xf=None):
    return np.full(h, y[-1], dtype=float)


def seasonal_naive(y, h, m, X=None, Xf=None):
    if m <= 1 or len(y) < m:
        return naive(y, h, m)
    last = y[-m:]
    return np.array([last[i % m] for i in range(h)], dtype=float)


def drift(y, h, m, X=None, Xf=None):
    slope = (y[-1] - y[0]) / max(len(y) - 1, 1)
    return y[-1] + slope * np.arange(1, h + 1)


def window_average(y, h, m, X=None, Xf=None):
    w = m if m > 1 else min(len(y), 6)
    return np.full(h, float(np.mean(y[-w:])))


# ── exponential smoothing (small, dependency-free) ─────────────────────────
def _ets_run(y, m, alpha, beta, gamma, phi, trend, season):
    """One pass of an ETS-style recursion. Returns (sse, final state)."""
    n = len(y)
    if season and m > 1:
        l0 = float(np.mean(y[:m]))
        b0 = float((np.mean(y[m:2 * m]) - np.mean(y[:m])) / m) if trend and n >= 2 * m else 0.0
        s = (y[:m] - l0) if season == "add" else (y[:m] / l0 if l0 else np.ones(m))
        s = np.array(s, dtype=float)
    else:
        l0, s = float(y[0]), None
        b0 = float(y[1] - y[0]) if trend and n > 1 else 0.0
    lv, b = l0, b0
    sse = 0.0
    for t in range(n):
        lb = lv + (phi * b if trend else 0.0)
        if s is not None:
            si = s[t % m]
            yhat = lb + si if season == "add" else lb * si
        else:
            yhat = lb
        e = y[t] - yhat
        sse += e * e
        if s is not None:
            if season == "add":
                new_l = alpha * (y[t] - si) + (1 - alpha) * lb
                s[t % m] = gamma * (y[t] - new_l) + (1 - gamma) * si
            else:
                new_l = alpha * (y[t] / si if si else y[t]) + (1 - alpha) * lb
                s[t % m] = gamma * (y[t] / new_l if new_l else 1.0) + (1 - gamma) * si
        else:
            new_l = alpha * y[t] + (1 - alpha) * lb
        if trend:
            b = beta * (new_l - lv) + (1 - beta) * phi * b
        lv = new_l
    return sse, (lv, b, s, n)


def _ets_forecast(state, h, m, phi, trend, season):
    lv, b, s, n = state
    out = np.empty(h)
    damp = 0.0
    for i in range(1, h + 1):
        damp += phi ** i if trend else 0.0
        base = lv + damp * b
        if s is not None:
            si = s[(n + i - 1) % m]
            out[i - 1] = base + si if season == "add" else base * si
        else:
            out[i - 1] = base
    return out


_ALPHAS = (0.1, 0.3, 0.6, 0.9)
_BETAS = (0.01, 0.1, 0.3)
_GAMMAS = (0.05, 0.2, 0.5)


def _ets(y, h, m, trend=False, season=None, damped=False):
    y = np.asarray(y, dtype=float)
    if season == "mul" and (y <= 0).any():
        season = "add"
    phis = (0.9, 0.98) if damped else (1.0,)
    best = None
    grid = itertools.product(_ALPHAS, _BETAS if trend else (0.0,), _GAMMAS if season else (0.0,), phis)
    for a, b, g, p in grid:
        if trend and b > a:
            continue
        sse, state = _ets_run(y, m, a, b, g, p, trend, season)
        if np.isfinite(sse) and (best is None or sse < best[0]):
            best = (sse, state, p)
    assert best is not None
    return _ets_forecast(best[1], h, m, best[2], trend, season)


def ses(y, h, m, X=None, Xf=None):
    return _ets(y, h, m)


def holt_damped(y, h, m, X=None, Xf=None):
    return _ets(y, h, m, trend=True, damped=True)


def holt_winters_add(y, h, m, X=None, Xf=None):
    return _ets(y, h, m, trend=True, season="add", damped=True)


def holt_winters_mul(y, h, m, X=None, Xf=None):
    return _ets(y, h, m, trend=True, season="mul", damped=True)


# ── Theta and Comb (seasonally adjusted, M3/M4 style) ──────────────────────
def _seasonal_indices(y, m):
    """Classical multiplicative indices when the data allow it, else None."""
    if m <= 1 or len(y) < 2 * m or (y <= 0).any():
        return None
    # seasonality test: lag-m autocorrelation (Assimakopoulos & Nikolopoulos 2000)
    yc = y - y.mean()
    acf = [np.sum(yc[k:] * yc[:-k]) / np.sum(yc * yc) for k in range(1, m + 1)]
    limit = 1.645 * np.sqrt((1 + 2 * np.sum(np.square(acf[:-1]))) / len(y))
    if abs(acf[-1]) <= limit:
        return None
    from .profile import decompose

    dec = decompose(y, m)
    trend = np.where(dec["trend"] > 0, dec["trend"], np.nan)
    ratio = y / trend
    idx = np.array([np.nanmean(ratio[i::m]) for i in range(m)])
    if not np.all(np.isfinite(idx)) or (idx <= 0).any():
        return None
    return idx / idx.mean()


def _deseason(y, m):
    idx = _seasonal_indices(np.asarray(y, dtype=float), m)
    if idx is None:
        return np.asarray(y, dtype=float), None
    return y / np.resize(idx, len(y)), idx


def _reseason(f, idx, n, m):
    if idx is None:
        return f
    return f * np.array([idx[(n + i) % m] for i in range(len(f))])


def theta(y, h, m, X=None, Xf=None):
    y = np.asarray(y, dtype=float)
    ya, idx = _deseason(y, m)
    n = len(ya)
    best = None
    for a in _ALPHAS:
        sse, state = _ets_run(ya, 1, a, 0, 0, 1, False, None)
        if best is None or sse < best[0]:
            best = (sse, state, a)
    lv, a = best[1][0], best[2]
    b0 = np.polyfit(np.arange(n), ya, 1)[0]
    hh = np.arange(1, h + 1)
    f = lv + b0 / 2 * ((hh - 1) + 1 / a - (1 - a) ** n / a)
    return _reseason(f, idx, n, m)


def comb(y, h, m, X=None, Xf=None):
    y = np.asarray(y, dtype=float)
    ya, idx = _deseason(y, m)
    f = (_ets(ya, h, 1) + _ets(ya, h, 1, trend=True) + _ets(ya, h, 1, trend=True, damped=True)) / 3
    return _reseason(f, idx, len(ya), m)


# ── driver regression (what-if and explanations) ───────────────────────────
def design(n0: int, n: int, m: int, X: np.ndarray | None) -> np.ndarray:
    """Columns: intercept, trend, season (dummies or Fourier), drivers."""
    t = np.arange(n0, n0 + n, dtype=float)
    cols = [np.ones(n), t]
    if m > 1:
        if m <= 13:
            for k in range(1, m):
                cols.append((t.astype(int) % m == k).astype(float))
        else:
            for k in range(1, 4):
                cols += [np.sin(2 * np.pi * k * t / m), np.cos(2 * np.pi * k * t / m)]
    D = np.column_stack(cols)
    if X is not None and X.size:
        D = np.column_stack([D, X])
    return D


def fit_regression(y, m, X=None, ridge=1e-6):
    D = design(0, len(y), m, X)
    scale = np.maximum(np.abs(D).max(axis=0), 1e-12)
    Ds = D / scale
    A = Ds.T @ Ds + ridge * np.eye(Ds.shape[1])
    beta_s = np.linalg.solve(A, Ds.T @ y)
    resid = y - Ds @ beta_s
    dof = max(len(y) - Ds.shape[1], 1)
    sigma2 = float(resid @ resid / dof)
    cov_s = sigma2 * np.linalg.inv(A)
    beta = beta_s / scale
    se = np.sqrt(np.maximum(np.diag(cov_s), 0)) / scale
    return {"beta": beta, "se": se, "sigma": np.sqrt(sigma2), "n_base": D.shape[1] - (X.shape[1] if X is not None and X.size else 0),
            "fitted": D @ beta}


def regression(y, h, m, X=None, Xf=None):
    y = np.asarray(y, dtype=float)
    fit = fit_regression(y, m, X)
    Df = design(len(y), h, m, Xf)
    return Df @ fit["beta"]


# ── statsforecast (optional) ───────────────────────────────────────────────
def _sf(name):
    def f(y, h, m, X=None, Xf=None):
        import statsforecast.models as sfm

        model = getattr(sfm, name)(season_length=max(m, 1))
        return np.asarray(model.forecast(y=np.asarray(y, dtype=float), h=h)["mean"], dtype=float)

    f.__name__ = f"sf_{name}"
    return f


def statsforecast_available() -> bool:
    try:
        import statsforecast  # noqa: F401
        return True
    except Exception:
        return False


CATALOGUE: dict[str, ModelSpec] = {s.key: s for s in [
    ModelSpec("naive", "Naive (last value)", "baseline", naive, about="Repeats the last value."),
    ModelSpec("seasonal_naive", "Seasonal naive", "baseline", seasonal_naive, min_seasons=1,
              about="Repeats the same period last season. The benchmark to beat."),
    ModelSpec("drift", "Drift", "baseline", drift, about="Straight line from the first to the last value."),
    ModelSpec("window_average", "Moving average", "baseline", window_average, about="Average of the last season."),
    ModelSpec("ses", "Simple exponential smoothing", "statistical", ses, about="Weighted average, recent values count more."),
    ModelSpec("holt_damped", "Damped trend (Holt)", "statistical", holt_damped, min_length=6,
              about="Level and a trend that flattens out."),
    ModelSpec("hw_add", "Holt-Winters (additive)", "statistical", holt_winters_add, min_seasons=2,
              about="Level, damped trend and a season of fixed size."),
    ModelSpec("hw_mul", "Holt-Winters (multiplicative)", "statistical", holt_winters_mul, min_seasons=2,
              about="Level, damped trend and a season that grows with the level."),
    ModelSpec("theta", "Theta", "statistical", theta, min_length=6,
              about="M3 competition winner: smoothed level plus half the long-run trend."),
    ModelSpec("comb", "Comb (SES + Holt + damped)", "statistical", comb, min_length=6,
              about="Average of three smoothing models, the M4 competition benchmark."),
    ModelSpec("regression", "Driver regression", "drivers", regression, min_length=12, uses_drivers=True,
              about="Trend, season and your driver columns (price, promotion …). Powers what-if scenarios."),
    ModelSpec("auto_ets", "AutoETS (statsforecast)", "statsforecast", _sf("AutoETS"), min_length=8,
              about="Automatic exponential smoothing model selection.", licence="Apache-2.0 (Nixtla statsforecast)"),
    ModelSpec("auto_arima", "AutoARIMA (statsforecast)", "statsforecast", _sf("AutoARIMA"), min_length=12,
              about="Automatic ARIMA model selection.", licence="Apache-2.0 (Nixtla statsforecast)"),
    ModelSpec("auto_theta", "AutoTheta (statsforecast)", "statsforecast", _sf("AutoTheta"), min_length=8,
              about="Automatic Theta model selection.", licence="Apache-2.0 (Nixtla statsforecast)"),
]}

DEFAULT_MODELS = ["naive", "seasonal_naive", "drift", "window_average", "ses", "holt_damped", "hw_add", "hw_mul",
                  "theta", "comb", "regression", "auto_ets", "auto_arima", "auto_theta"]


def available(keys: list[str] | None = None) -> dict[str, ModelSpec]:
    """Models that can run here: built-ins, optional libraries if installed, enabled foundation backends."""
    from . import backends

    out = {}
    sf = statsforecast_available()
    cat = {**CATALOGUE, **backends.enabled_specs()}
    for k in (keys or list(cat)):
        spec = cat.get(k)
        if spec is None or (spec.family == "statsforecast" and not sf):
            continue
        out[k] = spec
    return out
