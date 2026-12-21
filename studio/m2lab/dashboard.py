"""Project dashboard, the free first step: inventory, relatedness check and price check.

Pressing "Build dashboard" on a project runs only this. It reads what Studio already extracted for
each file (no file is read again, no model is called, nothing leaves the computer) and answers:

* **Inventory**: which files, what kind, how many pages, sheets and rows, and which tables are time
  series a forecast could use (the forecast harness's own detector decides).
* **Relatedness**: which files belong together, from shared part numbers, materials, standards and
  matching table columns. When they form separate groups, it says so plainly and suggests a split,
  so nobody pays to learn that the files tell different stories.
* **Price check**: about what a preview and a full dashboard would cost with the person's own
  models, and how that sits against this month's spend and cap. The preview is about 15% of the
  full estimate and never more than $1.

The paid steps (analysts, synthesiser, fact checker, designer) come later; this module never
spends anything.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .settings import Settings

# ── estimate constants (tokens) ─────────────────────────────────────────────
CHARS_PER_TOKEN = 3.5
MAX_CHARS = 40_000            # an analyst reads at most this much of one file's stored text
ANALYST_PROMPT = 900
ANALYST_OUT = 1_200
DRAWING_IN, DRAWING_OUT = 3_000, 600   # per page, as the eyes model is priced elsewhere (eyes.py)
SYNTH_EXTRA_IN, SYNTH_OUT = 1_500, 3_000
CHECK_SHARE = 0.5             # the fact checker rereads about half of what the synthesiser saw
DESIGN_IN, DESIGN_OUT = 2_000, 1_500
PREVIEW_CHARS = 6_000         # the preview reads only the start of each file
PREVIEW_SHARE, PREVIEW_MAX_USD = 0.15, 1.0

DRAWING_TYPES = {"engineering_drawing", "cad_model"}
KIND_LABEL = {"drawing": "drawing", "pdf": "PDF", "word": "Word file", "spreadsheet": "spreadsheet", "csv": "CSV",
              "text": "text file", "dxf": "drawing", "image": "image", "scan": "scan"}
RUNNING = {"queued", "extracting", "checking", "planning", "thinking", "forecasting", "publishing", "stopping"}
# a part number is the strongest link; materials and standards are weaker (many files share ISO 2768-m)
WEIGHT = {"part": 3, "material": 1, "standard": 0.5, "columns": 3}
LINK_AT = 2.0
COMMON_STANDARD = re.compile(r"^(ISO|EN|DIN)[ -]?(128|7200|2768)\b", re.I)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 or word.endswith('series') else 's'}"


def _text_chars(fx: dict) -> int:
    n = 0
    for e in fx.get("evidence") or []:
        if isinstance(e, dict) and e.get("kind", "text") == "text":
            n += len(str(e.get("text") or ""))
    return n


def _series(fx: dict) -> list[dict]:
    """Tables a forecast could use, found by the forecast harness's own detector."""
    try:
        from .forecast.data import FREQS, Table, detect
    except ImportError:  # forecasting extras missing: no forecast tile, nothing else changes
        return []
    out = []
    for t in fx.get("tables") or []:
        if not isinstance(t, dict) or not t.get("columns") or not t.get("rows"):
            continue
        try:
            sc = detect(Table(str(t.get("name") or "table"), list(t["columns"]), [list(r) for r in t["rows"]]))
        except (ValueError, TypeError, IndexError):
            continue
        if sc.date_column and sc.numeric and sc.confidence >= 0.5:
            out.append({"table": sc.table, "date_column": sc.date_column, "measures": sc.numeric[:6],
                        "frequency": FREQS[sc.frequency][0] if sc.frequency else "irregular",
                        "periods": sc.n_dates, "rows": t.get("row_count") or len(t["rows"])})
    return out


def _keys(fx: dict) -> dict[str, set[str]]:
    ent = fx.get("entities") or {}
    tb = fx.get("title_block") or {}
    dn = (tb.get("drawing_number") or {}).get("value") if isinstance(tb.get("drawing_number"), dict) else None
    parts = {str(p).upper() for p in ent.get("part_numbers") or [] if p}
    parts |= {str(b.get("part_number")).upper() for b in fx.get("bom") or [] if isinstance(b, dict) and b.get("part_number")}
    if dn:
        parts.add(str(dn).upper())
    std = {str(s).upper() for s in ent.get("standards") or [] if s}
    # a fastener standard used as a part number ("ISO-4017") is a part; a drawing convention is not a link
    std = {s for s in std if not COMMON_STANDARD.match(s)}
    cols = set()
    for t in fx.get("tables") or []:
        if isinstance(t, dict) and len(t.get("columns") or []) >= 3:
            cols.add("|".join(sorted(str(c).strip().lower() for c in t["columns"])))
    return {"part": parts, "material": {str(m) for m in ent.get("materials") or [] if m},
            "standard": std, "columns": cols}


def _title(fx: dict) -> str:
    tb = fx.get("title_block") or {}
    t = (tb.get("title") or {}).get("value") if isinstance(tb.get("title"), dict) else ""
    t = " ".join(str(t or "").split())[:80]
    return t.capitalize() if t.isupper() else t


def _kind(fx: dict) -> str:
    if fx.get("doc_type") in DRAWING_TYPES or fx.get("kind") == "dxf":
        return "drawing"
    k = fx.get("kind") or Path(fx.get("name", "")).suffix.lstrip(".").lower()
    return {"csv": "csv", "spreadsheet": "spreadsheet", "word": "word", "pdf": "pdf", "text": "text"}.get(k, k or "file")


def inventory(settings: Settings, ledger, projects, project: str) -> dict:
    """Every file in the project, from the newest read of each; files still being read are listed apart."""
    rows = ledger.list_jobs(limit=5000)
    pids = projects.projects_for_paths([r.get("source", "") for r in rows])
    newest: dict[str, dict] = {}
    for r, pid in zip(rows, pids):  # newest first
        if pid != project:
            continue
        newest.setdefault(r.get("source") or r["id"], r)
    files, waiting = [], []
    for r in newest.values():
        if r.get("status") != "done":
            waiting.append({"job": r["id"], "name": Path(r.get("source") or r["id"]).name,
                            "status": "reading" if r.get("status") in RUNNING else r.get("status") or "unknown"})
            continue
        try:
            result = json.loads((settings.outbox / r["id"] / "result.json").read_text())
        except (OSError, ValueError):
            waiting.append({"job": r["id"], "name": Path(r.get("source") or r["id"]).name, "status": "no result"})
            continue
        for fx in result.get("files") or []:
            if not isinstance(fx, dict) or not fx.get("name"):
                continue
            tables = [t for t in fx.get("tables") or [] if isinstance(t, dict)]
            files.append({
                "job": r["id"], "name": fx["name"], "kind": _kind(fx), "doc_type": fx.get("doc_type") or "",
                "pages": fx.get("page_count") or 0, "tables": len(tables),
                "rows": sum(int(t.get("row_count") or len(t.get("rows") or [])) for t in tables),
                "chars": _text_chars(fx), "series": _series(fx), "title": _title(fx),
                "_keys": _keys(fx),
            })
    files.sort(key=lambda f: f["name"].lower())
    return {"files": files, "waiting": waiting}


def _link(a: dict, b: dict) -> tuple[float, dict[str, list[str]]]:
    score, why = 0.0, {}
    for k, w in WEIGHT.items():
        shared = sorted(a["_keys"][k] & b["_keys"][k])
        if shared:
            score += w * min(len(shared), 3)
            why[k] = shared
    return score, why


def relatedness(files: list[dict]) -> dict:
    """Group files that share part numbers, materials, standards or table layouts (union-find)."""
    n = len(files)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    shared: dict[str, Counter] = {k: Counter() for k in ("part", "material", "standard")}
    for i in range(n):
        for j in range(i + 1, n):
            score, why = _link(files[i], files[j])
            if score >= LINK_AT:
                parent[find(i)] = find(j)
                for k in shared:
                    shared[k].update(why.get(k, []))
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in sorted(groups.values(), key=lambda m: (-len(m), files[m[0]]["name"].lower())):
        fs = [files[i] for i in members]
        parts = Counter(p for f in fs for p in f["_keys"]["part"]) if len(fs) > 1 else Counter()
        common = [p for p, c in parts.most_common(4) if c > 1]
        out.append({"files": [f["name"] for f in fs], "label": _group_label(fs, common),
                    "shares": common, "kinds": dict(Counter(f["kind"] for f in fs))})
    linked = sum(len(g["files"]) for g in out if len(g["files"]) > 1)
    big = out[0]["files"] if out else []
    if n <= 1:
        verdict, say = "single", "There is only one file, so there is nothing to join up."
    elif len(out) == 1:
        verdict = "related"
        say = _because(shared) or "They are linked through matching tables or shared names."
    elif len(big) >= max(2, round(n * 2 / 3)):
        verdict = "mostly"
        loose = n - len(big)
        say = (f"{_because(shared) or 'Most files are linked.'} {_plural(loose, 'file')} "
               f"{'does' if loose == 1 else 'do'} not link to the rest and will get {'its' if loose == 1 else 'their'} own card.")
    else:
        verdict = "separate"
        say = (f"These files tell {len(out)} separate stories: they share no part numbers or table layouts. "
               "One dashboard would mislead, so each group gets its own card. You could split them into projects.")
    return {"verdict": verdict, "summary": say, "groups": out, "linked": linked,
            "shared": {k: [x for x, _ in c.most_common(6)] for k, c in shared.items()}}


def _because(shared: dict[str, Counter]) -> str:
    bits = []
    if shared["part"]:
        bits.append("part numbers " + ", ".join(p for p, _ in shared["part"].most_common(3)))
    if shared["material"]:
        bits.append("materials " + ", ".join(p for p, _ in shared["material"].most_common(2)))
    return f"They share {' and '.join(bits)}." if bits else ""


def _group_label(fs: list[dict], common: list[str]) -> str:
    if len(fs) == 1:
        t = fs[0].get("title") or Path(fs[0]["name"]).stem.replace("_", " ").replace("-", " ").strip()
        return t[:1].upper() + t[1:]
    titled = sorted((f for f in fs if f.get("title")), key=lambda f: -len(f["_keys"]["part"]))
    if titled:
        return titled[0]["title"]
    if common:
        return f"Files about {common[0]}"
    return f"{len(fs)} linked files"


def _usd(tin: float, tout: float, price: tuple) -> float | None:
    pin, pout = price
    if pin is None or pout is None:
        return None
    return (tin * pin + tout * pout) / 1_000_000


def price(settings: Settings, files: list[dict], forecast: bool = True) -> dict:
    """About what a preview and a full dashboard would cost, with the person's own models."""
    if not settings.agent_enabled:
        return {"can": False, "reason": "Connect a model in Settings to see the price. This check was free.",
                "full_usd": None, "preview_usd": None}
    from .eyes import model_price

    main = settings.model
    eyes = settings.vision_model or settings.model
    pm, pe = model_price(settings, main), model_price(settings, eyes)
    tin = tout = ein = eout = 0.0
    pin = pout = 0.0
    for f in files:
        chars = min(f["chars"], MAX_CHARS)
        if f["kind"] == "drawing":
            pages = max(1, f["pages"] or 1)
            ein += pages * DRAWING_IN
            eout += pages * DRAWING_OUT
        else:
            tin += chars / CHARS_PER_TOKEN + ANALYST_PROMPT
            tout += ANALYST_OUT
        pin += min(f["chars"], PREVIEW_CHARS) / CHARS_PER_TOKEN + ANALYST_PROMPT
        pout += ANALYST_OUT / 2
    synth_in = len(files) * ANALYST_OUT + SYNTH_EXTRA_IN
    tin += synth_in + synth_in * CHECK_SHARE + DESIGN_IN
    tout += SYNTH_OUT + SYNTH_OUT * CHECK_SHARE + DESIGN_OUT
    a, b = _usd(tin, tout, pm), _usd(ein, eout, pe) if ein else 0.0
    full = None if a is None or b is None else round(a + b, 4)
    pin += synth_in / 2
    pout += SYNTH_OUT / 2
    raw = _usd(pin, pout, pm)
    preview = None if raw is None or full is None else round(min(raw, full * PREVIEW_SHARE, PREVIEW_MAX_USD), 4)
    if full is None:
        return {"can": False, "reason": "Studio does not know the price of your model yet. Open Settings > Model to refresh the list.",
                "full_usd": None, "preview_usd": None, "model": main, "eyes_model": eyes}
    return {"can": True, "reason": "", "full_usd": full, "preview_usd": preview, "model": main, "eyes_model": eyes,
            "local": settings.provider != "openrouter",
            "tokens": {"main_in": int(tin), "main_out": int(tout), "eyes_in": int(ein), "eyes_out": int(eout)},
            "forecast_free": forecast}


def _spend(settings: Settings, policy: dict, audit_path: Path) -> dict:
    from . import spend

    lim = policy.get("limits", {})
    cap = spend._num(lim.get("monthly_budget_usd")) or None
    return {"spent": round(spend.studio_month_spend(audit_path), 4), "cap": cap}


def check(settings: Settings, ledger, projects, project: str, policy: dict | None = None,
          audit_path: Path | None = None) -> dict:
    """The whole free first step for one project. Calls no model and changes nothing."""
    inv = inventory(settings, ledger, projects, project)
    files = inv["files"]
    rel = relatedness(files)
    series = [dict(s, file=f["name"]) for f in files for s in f["series"]]
    cost = price(settings, files, forecast=bool(series)) if files else {"can": False, "reason": "", "full_usd": None, "preview_usd": None}
    money = _spend(settings, policy or {}, audit_path) if audit_path else {"spent": 0.0, "cap": None}
    after = lambda v: None if v is None else round(money["spent"] + v, 4)  # noqa: E731
    fits_full = cost["full_usd"] is not None and (not money["cap"] or after(cost["full_usd"]) <= money["cap"])
    fits_preview = cost["preview_usd"] is not None and (not money["cap"] or after(cost["preview_usd"]) <= money["cap"])
    counts = Counter(f["kind"] for f in files)
    if not files:
        ready = "No file here has been read yet." if not inv["waiting"] else "Wait until Studio has read the files here."
    elif len(files) == 1:
        ready = "A dashboard works best with two or more files. You can still build one."
    elif rel["verdict"] == "separate":
        ready = "Ready to build, as one card per group."
    else:
        ready = "Ready to build."
    return {
        "project": project,
        "files": [{k: v for k, v in f.items() if not k.startswith("_")} for f in files],
        "waiting": inv["waiting"],
        "counts": {KIND_LABEL.get(k, k): c for k, c in counts.most_common()},
        "summary": _summary(files, counts, rel, series),
        "related": rel,
        "series": series,
        "price": cost,
        "spend": {**money, "after_preview": after(cost.get("preview_usd")), "after_full": after(cost.get("full_usd")),
                  "fits_preview": fits_preview, "fits_full": fits_full},
        "ready": ready,
        # the paid steps are the next pull request; say so rather than show a button that does nothing
        "paid_steps_available": False,
        "free": True,
    }


def _summary(files, counts, rel, series) -> str:
    if not files:
        return ""
    kinds = ", ".join(_plural(c, KIND_LABEL.get(k, k)) for k, c in counts.most_common())
    s = f"{_plural(len(files), 'file')}: {kinds}."
    if rel["verdict"] in {"related", "mostly"} and rel["linked"] > 1:
        s += f" {rel['linked']} of them share part numbers, materials or table layouts."
    if series:
        s += f" {_plural(len(series), 'time series')} found, so a forecast can be added for free."
    return s
