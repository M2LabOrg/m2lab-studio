"""Hierarchical forecasts that add up (product → region → total).

Each node of the hierarchy gets its own best model (picked by backtest).
Separate forecasts rarely add up, so they are *reconciled*:

* ``bottom_up``   forecast the lowest level, add it up
* ``ols``         least-squares projection onto coherent forecasts
* ``wls_struct``  same, weighted by how many series a node aggregates
* ``mint_shrink`` MinT (Wickramasuriya, Athanasopoulos & Hyndman 2019) with a
                  shrunk covariance of the backtest errors

``auto`` scores every method on the backtest windows and keeps the most
accurate one. The reconciled numbers always add up exactly.
"""

from __future__ import annotations

from typing import Callable

import numpy as np

from . import backtest as bt
from .models import ModelSpec
from .profile import interpolate

METHODS = ("bottom_up", "ols", "wls_struct", "mint_shrink")


def nodes_from(bottom_keys: list[tuple], names: list[str]) -> tuple[list[tuple], np.ndarray]:
    """All aggregation nodes (total first, bottom last) and the summing matrix S."""
    levels = len(names)
    nodes: list[tuple] = [()]
    for depth in range(1, levels + 1):
        for k in sorted({b[:depth] for b in bottom_keys}):
            nodes.append(k)
    S = np.array([[1.0 if b[:len(n)] == n else 0.0 for b in bottom_keys] for n in nodes])
    return nodes, S


def node_label(node: tuple, names: list[str]) -> str:
    if not node:
        return "Total"
    return " / ".join(f"{v}" for v in node)


def prepare(series: np.ndarray) -> np.ndarray:
    """Leading gaps are 'not sold yet' (0); inner gaps are interpolated."""
    y = np.asarray(series, dtype=float).copy()
    ok = np.flatnonzero(~np.isnan(y))
    if not len(ok):
        return np.zeros_like(y)
    y[: ok[0]] = 0.0
    return interpolate(y)


def reconcile(base: np.ndarray, S: np.ndarray, method: str, W: np.ndarray | None = None) -> np.ndarray:
    """base: (nodes, h) base forecasts → coherent (nodes, h)."""
    nb = S.shape[1]
    if method == "bottom_up":
        return S @ base[-nb:]
    if method == "ols":
        Winv = np.eye(S.shape[0])
    elif method == "wls_struct":
        Winv = np.diag(1.0 / S.sum(axis=1))
    elif method == "mint_shrink":
        if W is None:
            raise ValueError("mint_shrink needs an error covariance")
        Winv = np.linalg.pinv(W)
    else:
        raise ValueError(method)
    P = np.linalg.solve(S.T @ Winv @ S, S.T @ Winv)
    return S @ (P @ base)


def shrink_cov(E: np.ndarray) -> np.ndarray:
    """Schäfer–Strimmer shrinkage of the error covariance towards its diagonal. E: (samples, nodes)."""
    n = E.shape[0]
    Ec = E - E.mean(axis=0)
    cov = Ec.T @ Ec / max(n - 1, 1)
    sd = np.sqrt(np.maximum(np.diag(cov), 1e-12))
    Z = Ec / sd
    corr = Z.T @ Z / max(n - 1, 1)
    w = Z[:, :, None] * Z[:, None, :]
    var_r = w.var(axis=0, ddof=1) * n / max((n - 1) ** 2, 1) if n > 2 else np.ones_like(corr)
    off = ~np.eye(len(sd), dtype=bool)
    lam = float(np.clip(var_r[off].sum() / max((corr[off] ** 2).sum(), 1e-12), 0, 1)) if off.any() else 1.0
    shrunk = (1 - lam) * corr
    np.fill_diagonal(shrunk, 1.0)
    return shrunk * np.outer(sd, sd)


def run(panel, h: int, windows: int, specs: dict[str, ModelSpec], method: str = "auto",
        on_progress: Callable[[str, dict], None] | None = None) -> dict:
    keys = list(panel.bottom)
    nodes, S = nodes_from(keys, panel.hierarchy)
    bottom = np.vstack([prepare(panel.bottom[k]) for k in keys])
    Y = S @ bottom                                   # every node's history, coherent by construction
    m = panel.season_length
    nonneg = bool((bottom >= 0).all())
    per_node, base_bt, base_final = [], [], []
    for i, node in enumerate(nodes):
        label = node_label(node, panel.hierarchy)
        if on_progress:
            on_progress("node", {"node": label, "i": i + 1, "of": len(nodes)})
        res = bt.run_backtest(Y[i], m, h, specs, windows=windows)
        best = res["ranking"][0] if res["ranking"] else "naive"
        r = res["models"][best]
        per_node.append({"node": label, "level": len(node), "model": best, "label": r["label"],
                         "mase": r.get("mase")})
        base_bt.append(np.asarray(r["forecasts"]))  # (windows, h)
        with np.errstate(all="ignore"):
            fc = np.asarray(specs[best].fn(Y[i], h, m, None, None), dtype=float)[:h]
        base_final.append(fc)
    orig = bt.origins(Y.shape[1], h, windows, h, max(2 * m if m > 1 else 8, 8))
    nwin = min(len(b) for b in base_bt)
    orig = orig[-nwin:]
    base_bt_arr = np.stack([b[-nwin:] for b in base_bt])     # (nodes, windows, h)
    actual = np.stack([Y[:, o:o + h] for o in orig], axis=1)  # (nodes, windows, h)
    errs = base_bt_arr - actual
    E = errs.transpose(1, 2, 0).reshape(-1, len(nodes))
    W = shrink_cov(E) if E.shape[0] >= 3 else None
    scales = np.array([[bt.mase_scale(Y[i, :o], m) for o in orig] for i in range(len(nodes))])  # (nodes, windows)

    def score(method_name: str | None):
        per = np.zeros(len(nodes))
        rec_err = []
        for j in range(len(orig)):
            base = base_bt_arr[:, j, :]
            fc = base if method_name is None else reconcile(base, S, method_name, W)
            if nonneg and method_name is not None:
                fc = S @ np.maximum(fc[-S.shape[1]:], 0)
            e = fc - actual[:, j, :]
            rec_err.append(e)
            per += np.mean(np.abs(e), axis=1) / scales[:, j]
        return per / len(orig), rec_err

    base_mase, _ = score(None)
    table = {"base": base_mase}
    errors_by = {}
    for mth in METHODS:
        if mth == "mint_shrink" and W is None:
            continue
        try:
            table[mth], errors_by[mth] = score(mth)
        except np.linalg.LinAlgError:
            continue
    chosen = method if method in errors_by else min(errors_by, key=lambda k: float(np.mean(table[k])))
    final = reconcile(np.vstack(base_final), S, chosen, W)
    clipped = False
    if nonneg and (final < 0).any():
        final = S @ np.maximum(final[-S.shape[1]:], 0)
        clipped = True
    widths = {lv: [] for lv in (80, 95)}
    for i in range(len(nodes)):
        w = bt.interval_widths([e[i] for e in errors_by[chosen]], h)
        for lv in w:
            widths[lv].append(w[lv].tolist())
    levels = sorted({len(n) for n in nodes})
    by_level = {}
    for lv in levels:
        idx = [i for i, n in enumerate(nodes) if len(n) == lv]
        by_level[lv] = {k: float(np.mean(v[idx])) for k, v in table.items()}
    coherent = bool(np.allclose(S @ final[-S.shape[1]:], final, rtol=1e-6, atol=1e-6))
    return {
        "levels": ["Total"] + panel.hierarchy, "nodes": [node_label(n, panel.hierarchy) for n in nodes],
        "node_level": [len(n) for n in nodes], "per_node": per_node, "method": chosen,
        "methods_scored": {k: float(np.mean(v)) for k, v in table.items()}, "by_level": by_level,
        "history": Y.tolist(), "forecast": final.tolist(), "base_forecast": np.vstack(base_final).tolist(),
        "interval_80": widths[80], "interval_95": widths[95], "coherent": coherent, "clipped_negative": clipped,
        "windows": len(orig),
    }
