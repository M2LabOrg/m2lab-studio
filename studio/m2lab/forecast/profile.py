"""Profile a series, find anomalies and clean it. numpy only, deterministic."""

from __future__ import annotations

import numpy as np


def interpolate(y: np.ndarray) -> np.ndarray:
    """Fill gaps linearly; leading/trailing gaps take the nearest value."""
    y = np.asarray(y, dtype=float).copy()
    ok = ~np.isnan(y)
    if ok.all() or not ok.any():
        return y
    idx = np.arange(len(y))
    y[~ok] = np.interp(idx[~ok], idx[ok], y[ok])
    return y


def trim(y: np.ndarray) -> tuple[np.ndarray, int]:
    """Drop leading NaNs (a series that starts later). Returns (series, offset)."""
    ok = np.flatnonzero(~np.isnan(y))
    if not len(ok):
        return y[:0], len(y)
    return y[ok[0]:], int(ok[0])


def decompose(y: np.ndarray, m: int) -> dict:
    """Classical additive decomposition (centred moving average + seasonal means).

    Returns trend, seasonal, remainder arrays and Hyndman's strength measures
    (0 = none, 1 = strong).
    """
    y = interpolate(y)
    n = len(y)
    if m > 1 and n >= 2 * m:
        if m % 2 == 0:
            w = np.r_[0.5, np.ones(m - 1), 0.5] / m
        else:
            w = np.ones(m) / m
        half = len(w) // 2
        trend = np.full(n, np.nan)
        conv = np.convolve(y, w, mode="valid")
        trend[half:half + len(conv)] = conv
        detr = y - trend
        seas_idx = np.array([np.nanmean(detr[i::m]) for i in range(m)])
        seas_idx -= seas_idx.mean()
        seasonal = np.resize(seas_idx, n)
        # extend the trend to the ends linearly so the remainder is defined everywhere
        t = np.arange(n)
        okidx = np.flatnonzero(~np.isnan(trend))
        k = min(m, len(okidx))
        head, tail = okidx[:k], okidx[-k:]
        b, a = np.polyfit(t[head], trend[head], 1)
        trend[: head[0]] = a + b * t[: head[0]]
        b, a = np.polyfit(t[tail], trend[tail], 1)
        trend[tail[-1] + 1:] = a + b * t[tail[-1] + 1:]
    else:
        t = np.arange(n)
        win = max(3, min(n // 4 * 2 + 1, 7))
        pad = np.pad(y, win // 2, mode="edge")
        trend = np.convolve(pad, np.ones(win) / win, mode="valid")[:n]
        seasonal = np.zeros(n)
    remainder = y - trend - seasonal
    with np.errstate(all="ignore"):
        vr = np.var(remainder)
        st = max(0.0, 1 - vr / np.var(seasonal + remainder)) if m > 1 and np.var(seasonal + remainder) > 0 else 0.0
        tt = max(0.0, 1 - vr / np.var(trend + remainder)) if np.var(trend + remainder) > 0 else 0.0
    return {"trend": trend, "seasonal": seasonal, "remainder": remainder,
            "seasonal_strength": float(st), "trend_strength": float(tt)}


def anomalies(y: np.ndarray, m: int, threshold: float = 3.5) -> list[dict]:
    """Points far from trend + season (robust z-score of the remainder, MAD scale)."""
    ok = ~np.isnan(y)
    if ok.sum() < max(8, 2 * m if m > 1 else 8):
        return []
    dec = decompose(y, m)
    r = dec["remainder"]
    med = np.median(r[ok])
    mad = np.median(np.abs(r[ok] - med)) * 1.4826
    if mad <= 1e-12:
        return []
    z = (r - med) / mad
    expected = dec["trend"] + dec["seasonal"]
    out = []
    for i in np.flatnonzero(ok & (np.abs(z) > threshold)):
        exp = float(expected[i])
        out.append({"index": int(i), "value": float(y[i]), "expected": exp, "z": round(float(z[i]), 1),
                    "pct": (float(y[i]) / exp - 1) * 100 if abs(exp) > 1e-9 else None})
    return out


def profile(y: np.ndarray, m: int, freq_days: float) -> dict:
    """Plain facts about a series that drive the plan and the explanation."""
    y = np.asarray(y, dtype=float)
    ok = ~np.isnan(y)
    vals = y[ok]
    n = len(y)
    out: dict = {"length": n, "missing": int((~ok).sum()), "zeros": int((vals == 0).sum()),
                 "negatives": int((vals < 0).sum()), "min": float(vals.min()) if len(vals) else None,
                 "max": float(vals.max()) if len(vals) else None, "mean": float(vals.mean()) if len(vals) else None}
    if len(vals) < 4:
        out["usable"] = False
        return out
    out["usable"] = True
    dec = decompose(y, m)
    out["seasonal_strength"] = round(dec["seasonal_strength"], 2)
    out["trend_strength"] = round(dec["trend_strength"], 2)
    # growth per year from a straight line through the series
    t = np.arange(n)[ok]
    b, a = np.polyfit(t, vals, 1)
    level = float(np.mean(vals))
    periods_per_year = 365.25 / freq_days
    out["growth_per_year_pct"] = round(b * periods_per_year / level * 100, 1) if abs(level) > 1e-9 else None
    if m > 1 and n >= 2 * m:
        idx = np.resize(np.arange(m), n)
        prof = np.array([np.nanmean(dec["seasonal"][idx == i]) for i in range(m)])
        out["season_peak"] = int(np.argmax(prof))
        out["season_trough"] = int(np.argmin(prof))
        out["season_amplitude_pct"] = round(float((prof.max() - prof.min()) / abs(level) * 100), 1) if abs(level) > 1e-9 else None
    out["intermittent"] = bool(out["zeros"] > 0.3 * len(vals))
    out["anomalies"] = anomalies(y, m)
    return out


def clean(y: np.ndarray, m: int, fix_anomalies: bool = False) -> tuple[np.ndarray, list[str]]:
    """Fill gaps and (optionally) replace anomalies with the expected value."""
    notes = []
    y = np.asarray(y, dtype=float).copy()
    miss = int(np.isnan(y).sum())
    if miss:
        y = interpolate(y)
        notes.append(f"Filled {miss} missing period(s) by linear interpolation.")
    if fix_anomalies:
        an = anomalies(y, m)
        for a in an:
            y[a["index"]] = a["expected"]
        if an:
            notes.append(f"Replaced {len(an)} anomal{'y' if len(an) == 1 else 'ies'} with the expected value before modelling.")
    return y, notes
