"""Small, dependency-free SVG charts (they open in any browser and in Markdown).

All text comes from untrusted files (column and category names), so every
label is XML-escaped.
"""

from __future__ import annotations

import math
from xml.sax.saxutils import escape

# Studio brand tokens (light). Forecast = brand gold; scenarios use the validated
# categorical slots 2-4 (blue, green, violet) that pass the CVD checks next to it.
INK, MUTED, GRID = "#1d1d1f", "#6e6e73", "#e3e3e8"
HIST, FC, BAND95, BAND80, ANOM = "#424245", "#c9861f", "#f8eedb", "#f0d9ad", "#b3261e"
PALETTE = ["#257de0", "#008a17", "#6a4ce2", "#ec4647", "#ee7fac", "#00b894"]


def _nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if not math.isfinite(lo) or not math.isfinite(hi):
        return [0.0]
    if hi - lo < 1e-12:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    stepv = min((s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw), default=raw)
    start = math.floor(lo / stepv) * stepv
    out, v = [], start
    while v <= hi + stepv * 0.5 and len(out) < 12:
        out.append(round(v, 10))
        v += stepv
    return out


def _fmt(v: float) -> str:
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.1f}B"
    if a >= 1e6:
        return f"{v / 1e6:.1f}M"
    if a >= 1e4:
        return f"{v / 1e3:.0f}k"
    if a >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:.0f}" if a >= 10 else f"{v:.2g}"


def forecast_chart(title: str, hist_labels: list[str], hist: list[float], fc_labels: list[str], fc: list[float],
                   bands: dict[int, tuple[list[float], list[float]]] | None = None, anomalies: list[int] | None = None,
                   scenarios: dict[str, list[float]] | None = None, unit: str = "", max_hist: int = 120,
                   width: int = 880, height: int = 360) -> str:
    """History (black), forecast (blue) with interval bands, anomalies (red), scenarios (dashed)."""
    cut = max(0, len(hist) - max_hist)
    hist, hist_labels = hist[cut:], hist_labels[cut:]
    anomalies = [a - cut for a in (anomalies or []) if a >= cut]
    bands = bands or {}
    scenarios = scenarios or {}
    labels = hist_labels + fc_labels
    n = len(labels)
    vals = [v for v in hist if v is not None and math.isfinite(v)] + list(fc)
    for lo, hi in bands.values():
        vals += list(lo) + list(hi)
    for s in scenarios.values():
        vals += list(s)
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.06 or 1
    ticks = _nice_ticks(lo - pad, hi + pad)
    y0, y1 = ticks[0], ticks[-1]
    L, R, T, B = 64, 16, 44, 70 if len(scenarios) > 2 else 56
    pw, ph = width - L - R, height - T - B

    def X(i):
        return L + (i / max(n - 1, 1)) * pw

    def Y(v):
        return T + ph - (v - y0) / (y1 - y0) * ph

    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
         f'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="11" role="img" '
         f'aria-label="{escape(title, {chr(34): "&quot;"})}">',
         f'<rect width="{width}" height="{height}" fill="#fff"/>',
         f'<text x="{L}" y="22" font-size="14" font-weight="600" fill="{INK}">{escape(title)}</text>']
    for t in ticks:
        s.append(f'<line x1="{L}" x2="{width - R}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="{GRID}"/>')
        s.append(f'<text x="{L - 8}" y="{Y(t) + 4:.1f}" text-anchor="end" fill="{MUTED}">{escape(_fmt(t))}</text>')
    every = max(1, n // 8)
    for i in range(0, n, every):
        s.append(f'<text x="{X(i):.1f}" y="{T + ph + 18}" text-anchor="middle" fill="{MUTED}">{escape(labels[i])}</text>')
    k = len(hist)
    if fc_labels:
        xs = X(k - 0.5)
        s.append(f'<line x1="{xs:.1f}" x2="{xs:.1f}" y1="{T}" y2="{T + ph}" stroke="{MUTED}" stroke-dasharray="3 3"/>')
        s.append(f'<text x="{xs + 4:.1f}" y="{T + 10}" fill="{MUTED}">forecast</text>')
    for lv, color in ((95, BAND95), (80, BAND80)):
        if lv in bands:
            blo, bhi = bands[lv]
            pts = [f"{X(k + i):.1f},{Y(v):.1f}" for i, v in enumerate(bhi)] + \
                  [f"{X(k + i):.1f},{Y(v):.1f}" for i, v in reversed(list(enumerate(blo)))]
            s.append(f'<polygon points="{" ".join(pts)}" fill="{color}" opacity="0.9"><title>{lv}% interval</title></polygon>')
    path, pen = [], False
    for i, v in enumerate(hist):
        if v is None or not math.isfinite(v):
            pen = False
            continue
        path.append(f"{'L' if pen else 'M'}{X(i):.1f},{Y(v):.1f}")
        pen = True
    s.append(f'<path d="{" ".join(path)}" fill="none" stroke="{HIST}" stroke-width="1.6"/>')
    if fc:
        start = f"M{X(k - 1):.1f},{Y(hist[-1]):.1f} " if hist and hist[-1] is not None and math.isfinite(hist[-1]) else ""
        d = start + " ".join(f"{'L' if (i or start) else 'M'}{X(k + i):.1f},{Y(v):.1f}" for i, v in enumerate(fc))
        s.append(f'<path d="{d}" fill="none" stroke="{FC}" stroke-width="2.2"/>')
    for j, (name, sv) in enumerate(scenarios.items()):
        c = PALETTE[(j + 1) % len(PALETTE)]
        d = " ".join(f"{'L' if i else 'M'}{X(k + i):.1f},{Y(v):.1f}" for i, v in enumerate(sv))
        s.append(f'<path d="{d}" fill="none" stroke="{c}" stroke-width="1.8" stroke-dasharray="6 4"><title>{escape(name)}</title></path>')
    for a in anomalies:
        if 0 <= a < len(hist) and hist[a] is not None:
            s.append(f'<circle cx="{X(a):.1f}" cy="{Y(hist[a]):.1f}" r="4.5" fill="none" stroke="{ANOM}" stroke-width="2">'
                     f'<title>Anomaly {escape(hist_labels[a])}: {escape(_fmt(hist[a]))}</title></circle>')
    # legend
    items = [("History", HIST, ""), ("Forecast", FC, "")]
    if 80 in bands:
        items.append(("80% / 95% range", BAND80, "band"))
    if anomalies:
        items.append(("Anomaly", ANOM, "dot"))
    for j, name in enumerate(scenarios):
        items.append((name, PALETTE[(j + 1) % len(PALETTE)], "dash"))
    lx, ly = L, height - 14
    for text, color, kind in items:
        if kind == "band":
            s.append(f'<rect x="{lx}" y="{ly - 8}" width="16" height="9" fill="{color}"/>')
        elif kind == "dot":
            s.append(f'<circle cx="{lx + 8}" cy="{ly - 4}" r="4" fill="none" stroke="{color}" stroke-width="2"/>')
        else:
            dash = ' stroke-dasharray="5 3"' if kind == "dash" else ""
            s.append(f'<line x1="{lx}" x2="{lx + 16}" y1="{ly - 4}" y2="{ly - 4}" stroke="{color}" stroke-width="2.2"{dash}/>')
        s.append(f'<text x="{lx + 22}" y="{ly}" fill="{INK}">{escape(text[:40])}</text>')
        lx += 30 + 7 * min(len(text), 40)
        if lx > width - 120:
            lx, ly = L, ly + 16
    s.append("</svg>")
    return "\n".join(s)


def bar_chart(title: str, items: list[tuple[str, float]], ref: float | None = 1.0, ref_label: str = "seasonal naive",
              highlight: str | None = None, width: int = 880) -> str:
    """Horizontal bars (e.g. MASE per model, lower is better)."""
    items = items[:16]
    row = 24
    L, R, T = 230, 60, 40
    height = T + row * len(items) + 30
    vmax = max([v for _, v in items] + [ref or 0]) * 1.1 or 1
    pw = width - L - R
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
         f'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="11" role="img" aria-label="{escape(title, {chr(34): "&quot;"})}">',
         f'<rect width="{width}" height="{height}" fill="#fff"/>',
         f'<text x="16" y="22" font-size="14" font-weight="600" fill="{INK}">{escape(title)}</text>']
    for i, (label, v) in enumerate(items):
        y = T + i * row
        w = max(1, v / vmax * pw)
        color = FC if label == highlight else "#94a3b8"
        s.append(f'<text x="{L - 8}" y="{y + 15}" text-anchor="end" fill="{INK}">{escape(label[:38])}</text>')
        s.append(f'<rect x="{L}" y="{y + 4}" width="{w:.1f}" height="{row - 8}" rx="3" fill="{color}"/>')
        s.append(f'<text x="{L + w + 6:.1f}" y="{y + 15}" fill="{MUTED}">{v:.2f}</text>')
    if ref:
        x = L + ref / vmax * pw
        s.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T - 4}" y2="{T + row * len(items)}" stroke="{ANOM}" stroke-dasharray="4 3"/>')
        s.append(f'<text x="{x + 4:.1f}" y="{T + row * len(items) + 16}" fill="{ANOM}">{escape(ref_label)} = {ref:g}</text>')
    s.append("</svg>")
    return "\n".join(s)


def _r(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, 2) if abs(f) < 1e6 else round(f)


def chart_data(r: dict, max_hist: int = 240, max_nodes: int = 60) -> dict:
    """Compact series for the interactive chart in the Studio (numbers only; names stay text)."""
    cut = max(0, len(r["history"]) - max_hist)
    fc = r["forecast"]
    bands = {str(k): {"low": [_r(x) for x in v["low"]], "high": [_r(x) for x in v["high"]]}
             for k, v in fc["intervals"].items()}
    hist = [_r(x) for x in r["history"][cut:]]
    out = {
        "target": r["plan"]["target"], "frequency": r.get("frequency_label") or r.get("frequency"),
        "history": {"labels": r["history_labels"][cut:], "values": hist},
        "forecast": {"labels": fc["labels"], "values": [_r(x) for x in fc["values"]], "bands": bands,
                     "model": fc.get("model_label")},
        "anomalies": [{"label": a["label"], "value": _r(r["history"][a["index"]])}
                      for a in r["profile"].get("anomalies", []) if a["index"] >= cut],
        "scenarios": [{"name": s["name"], "values": [_r(x) for x in s["forecast"]], "difference_pct": _r(s.get("difference_pct"))}
                      for s in r.get("scenarios", []) if s.get("forecast")],
    }
    bt = r["backtest"]
    out["models"] = [{"label": m["label"], "mase": _r(m.get("mase")), "mae": _r(m.get("mae")), "rmse": _r(m.get("rmse")),
                      "mape": _r(m.get("mape")), "coverage_80": _r(m.get("coverage_80")), "family": m.get("family"),
                      "best": k == r["best"]}
                     for k in bt["ranking"] for m in [bt["models"][k]]]
    h = r.get("hierarchy") or {}
    if h.get("nodes") and h.get("history") is not None and h.get("forecast") is not None:
        nodes = []
        for i, name in enumerate(h["nodes"][:max_nodes]):
            f = [_r(x) for x in h["forecast"][i]]
            w80 = h.get("interval_80", [[]])[i] if h.get("interval_80") is not None else []
            w95 = h.get("interval_95", [[]])[i] if h.get("interval_95") is not None else []
            node = {"name": name, "level": h["node_level"][i], "history": [_r(x) for x in list(h["history"][i])[-len(hist):]],
                    "forecast": f}
            if len(w80) == len(f) and len(w95) == len(f):
                node["bands"] = {"80": {"low": [_r(a - b) for a, b in zip(f, w80)], "high": [_r(a + b) for a, b in zip(f, w80)]},
                                 "95": {"low": [_r(a - b) for a, b in zip(f, w95)], "high": [_r(a + b) for a, b in zip(f, w95)]}}
            nodes.append(node)
        out["levels"] = h.get("levels")
        out["nodes"] = nodes
    return out
