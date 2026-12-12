"""Optional foundation-model backends: time series, tabular and causal.

They sit next to the classical models and go through the same backtest, so a
foundation model is only chosen when it actually beats the simple baselines on
your data.

Nothing here is installed or downloaded by default. To switch a backend on:

    pip install "m2lab-studio[forecast-foundation]"   # or the single package
    export M2LAB_FORECAST_BACKENDS=chronos,timesfm,tabicl,causalpfn

Models run **on your machine**; your data is not sent anywhere. The first run
downloads the weights from Hugging Face.

Licences were checked on 12 Dec 2026 (Hugging Face model cards and PyPI):

=========== ============================== ============================ ==========
backend     code licence                   weights licence              default
=========== ============================== ============================ ==========
chronos     Apache-2.0 (chronos-forecasting) Apache-2.0 (Chronos-2/3/Bolt) allowed
timesfm     Apache-2.0 (timesfm)           Apache-2.0 (TimesFM 2.5)     allowed
tabicl      BSD-3-Clause (tabicl)          BSD-3-Clause (TabICL v2)     allowed
causalpfn   CausalPFN License v1.0         Apache-2.0                   allowed
            (Apache-2.0 text)
tabpfn      Apache-2.0 (tabpfn)            TabPFN licence: NON-COMMERCIAL blocked
=========== ============================== ============================ ==========

``tabpfn`` only runs if you also set ``M2LAB_ALLOW_NONCOMMERCIAL_MODELS=1``,
and every report then carries a licence warning. Excluded on licence grounds:
Moirai 2.0 (CC-BY-NC-4.0), TiRex (NXAI community licence), Do-PFN (no clear
licence for official weights found).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from functools import lru_cache

import numpy as np


@dataclass(frozen=True)
class Backend:
    key: str
    label: str
    kind: str                 # time-series | tabular | causal
    package: str              # import name
    pip: str                  # what to install
    default_model: str
    code_licence: str
    weights_licence: str
    commercial_ok: bool
    url: str

    def model_id(self) -> str:
        return os.environ.get(f"M2LAB_{self.key.upper()}_MODEL", self.default_model)


BACKENDS: dict[str, Backend] = {b.key: b for b in [
    Backend("chronos", "Chronos (Amazon)", "time-series", "chronos", "chronos-forecasting", "amazon/chronos-2",
            "Apache-2.0", "Apache-2.0", True, "https://huggingface.co/amazon/chronos-2"),
    Backend("timesfm", "TimesFM 2.5 (Google)", "time-series", "timesfm", "timesfm[torch]", "google/timesfm-2.5-200m-pytorch",
            "Apache-2.0", "Apache-2.0", True, "https://huggingface.co/google/timesfm-2.5-200m-pytorch"),
    Backend("tabicl", "TabICL v2 (Inria)", "tabular", "tabicl", "tabicl", "tabicl-regressor-v2-20260212.ckpt",
            "BSD-3-Clause", "BSD-3-Clause", True, "https://huggingface.co/jingang/TabICL"),
    Backend("causalpfn", "CausalPFN", "causal", "causalpfn", "causalpfn", "vdblm/causalpfn",
            "CausalPFN License v1.0 (Apache-2.0 text)", "Apache-2.0", True, "https://huggingface.co/vdblm/causalpfn"),
    Backend("tabpfn", "TabPFN (Prior Labs)", "tabular", "tabpfn", "tabpfn", "default",
            "Apache-2.0", "TabPFN licence: non-commercial, gated", False, "https://huggingface.co/Prior-Labs/tabpfn_3"),
]}

EXCLUDED = {
    "moirai": "Moirai 2.0 weights are CC-BY-NC-4.0 (non-commercial).",
    "tirex": "TiRex uses the NXAI community licence, with commercial terms for larger companies.",
    "do-pfn": "No clear licence for official Do-PFN weights was found.",
}


def requested() -> list[str]:
    raw = os.environ.get("M2LAB_FORECAST_BACKENDS", "")
    return [x.strip().lower() for x in raw.split(",") if x.strip()]


def noncommercial_allowed() -> bool:
    return os.environ.get("M2LAB_ALLOW_NONCOMMERCIAL_MODELS", "").lower() in {"1", "true", "yes"}


def _importable(pkg: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(pkg) is not None
    except (ImportError, ValueError):
        return False


def status() -> list[dict]:
    """What each backend needs, for `m2lab doctor` and the UI."""
    want = set(requested())
    out = []
    for b in BACKENDS.values():
        installed = _importable(b.package)
        blocked = not b.commercial_ok and not noncommercial_allowed()
        state = ("on" if b.key in want and installed and not blocked else
                 "blocked by licence" if b.key in want and blocked else
                 "not installed" if b.key in want else "off")
        out.append({"key": b.key, "label": b.label, "kind": b.kind, "state": state, "pip": b.pip,
                    "model": b.model_id(), "code_licence": b.code_licence, "weights_licence": b.weights_licence,
                    "commercial_ok": b.commercial_ok, "url": b.url})
    return out


def enabled() -> list[Backend]:
    return [BACKENDS[s["key"]] for s in status() if s["state"] == "on"]


# ── adapters ───────────────────────────────────────────────────────────────
def _to_np(x) -> np.ndarray:
    if isinstance(x, (list, tuple)):
        x = x[0]
    if hasattr(x, "detach"):
        x = x.detach().cpu().numpy()
    return np.asarray(x, dtype=float)


@lru_cache(maxsize=2)
def _chronos_pipeline(model_id: str):
    from chronos import BaseChronosPipeline

    return BaseChronosPipeline.from_pretrained(model_id, device_map="cpu")


def chronos_forecast(y, h, m, X=None, Xf=None):
    import torch

    pipe = _chronos_pipeline(BACKENDS["chronos"].model_id())
    q, _mean = pipe.predict_quantiles(torch.tensor(np.asarray(y, dtype=np.float32)), prediction_length=h,
                                      quantile_levels=[0.5])
    arr = _to_np(q)            # Bolt: (batch, h, q); Chronos-2/3: list of (variates, h, q)
    return arr.reshape(-1, arr.shape[-1])[:h, 0] if arr.ndim >= 2 else arr[:h]


@lru_cache(maxsize=1)
def _timesfm_model(model_id: str, max_h: int):
    import timesfm

    model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(model_id)
    model.compile(timesfm.ForecastConfig(max_context=1024, max_horizon=max(128, max_h), normalize_inputs=True,
                                         use_continuous_quantile_head=True, fix_quantile_crossing=True))
    return model


def timesfm_forecast(y, h, m, X=None, Xf=None):
    model = _timesfm_model(BACKENDS["timesfm"].model_id(), 2 ** math.ceil(math.log2(max(h, 1))))
    point, _q = model.forecast(horizon=h, inputs=[np.asarray(y, dtype=float)])
    return _to_np(point).reshape(-1)[:h]


def tabular_features(y: np.ndarray, h: int, m: int, X=None, Xf=None):
    """Turn a series into a regression table a tabular model can learn from.

    Features: time index, position in the season (sin/cos), driver columns, and
    an anchor value from one or more seasons back that is known for every step
    of the horizon (so the model never peeks at the future).
    """
    n = len(y)
    lag = m * math.ceil(h / m) if m > 1 else h
    full = np.r_[y, np.full(h, np.nan)]
    t = np.arange(n + h, dtype=float)
    cols = [t]
    if m > 1:
        cols += [np.sin(2 * np.pi * t / m), np.cos(2 * np.pi * t / m)]
    anchor = np.r_[np.full(lag, np.nan), full[:-lag]] if lag < n + h else np.full(n + h, np.nan)
    cols.append(anchor)
    if X is not None and Xf is not None and X.size:
        cols += list(np.vstack([X, Xf]).T)
    F = np.column_stack(cols)
    rows = np.arange(lag, n)
    return F[rows], y[rows], F[n:]


def _tabular(make):
    def f(y, h, m, X=None, Xf=None):
        Xtr, ytr, Xte = tabular_features(np.asarray(y, dtype=float), h, m, X, Xf)
        if len(ytr) < 8:
            raise ValueError("Not enough history for the tabular model.")
        model = make()
        model.fit(Xtr, ytr)
        return np.asarray(model.predict(Xte), dtype=float)
    return f


def _make_tabicl():
    from tabicl import TabICLRegressor

    return TabICLRegressor(checkpoint_version=BACKENDS["tabicl"].model_id(), device="cpu")


def _make_tabpfn():
    from tabpfn import TabPFNRegressor

    return TabPFNRegressor(device="cpu")


FORECASTERS = {"chronos": chronos_forecast, "timesfm": timesfm_forecast,
               "tabicl": _tabular(_make_tabicl), "tabpfn": _tabular(_make_tabpfn)}


def enabled_specs() -> dict:
    from .models import ModelSpec

    out = {}
    for b in enabled():
        fn = FORECASTERS.get(b.key)
        if fn is None:
            continue
        uses = b.kind == "tabular"
        out[f"fm_{b.key}"] = ModelSpec(
            f"fm_{b.key}", b.label, "foundation", fn, min_length=16, uses_drivers=False,
            about=f"{b.kind.replace('-', ' ').capitalize()} foundation model ({b.model_id()}), runs locally."
                  + (" Uses your driver columns when present." if uses else ""),
            licence=f"code {b.code_licence}; weights {b.weights_licence}")
    return out


def causal_effect(X: np.ndarray, t: np.ndarray, y: np.ndarray) -> dict | None:
    """Average effect of a 0/1 treatment with CausalPFN, if enabled. None otherwise."""
    if "causalpfn" not in {b.key for b in enabled()}:
        return None
    from causalpfn import ATEEstimator

    est = ATEEstimator(device="cpu", model_path=BACKENDS["causalpfn"].model_id())
    est.fit(np.asarray(X, dtype=np.float32), np.asarray(t, dtype=np.float32), np.asarray(y, dtype=np.float32))
    return {"ate": float(est.estimate_ate()), "method": "CausalPFN (in-context causal foundation model)"}
