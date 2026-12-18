"""Deterministic first pass: a type guess, rule-based findings and graph facts.

This is what M2Lab Studio does with no model connected (offline mode), and it seeds
the agent when one is. The agent may confirm, override or extend all of it;
these rules never claim more than the evidence shows, and every finding
cites evidence IDs.
"""

from __future__ import annotations

import re
from collections import Counter

from .extract.parsers import EXPECTED_DRAWING_FIELDS, REQUIRED_DRAWING_FIELDS

SEVERITIES = ("critical", "major", "minor", "info")

DOC_TYPES = {
    "engineering_drawing": "Engineering drawing",
    "cad_model": "CAD file",
    "bill_of_materials": "Bill of materials",
    "technical_document": "Technical document (spec, datasheet, report, procedure)",
    "spreadsheet": "Spreadsheet / data table",
    "time_series": "Time series (dated numbers: sales, demand, KPIs)",
    "data_file": "Data file (JSON, XML, YAML, logs)",
    "image": "Image or photo",
    "receipt": "Receipt or bill",
    "book_pages": "Book or article pages (scanned)",
    "notes": "Notes (scanned)",
    "general_document": "General document",
    "unknown": "Unknown",
}

SKILL_FOR_TYPE = {
    "engineering_drawing": "engineering-drawing",
    "cad_model": "engineering-drawing",
    "bill_of_materials": "bill-of-materials",
    "technical_document": "technical-document",
    "spreadsheet": "data-and-tables",
    "time_series": "time-series-forecasting",
    "data_file": "data-and-tables",
    "image": "image",
    "receipt": "receipt",
    "book_pages": "scanned-pages",
    "notes": "scanned-pages",
    "general_document": "general-file",
    "unknown": "general-file",
}

_TECH_WORDS = re.compile(r"(?i)\b(specification|datasheet|data sheet|test report|procedure|requirement|shall|"
                         r"inspection|tolerance|material certificate|calculation|method statement|ITP)\b")


def guess_type(fx: dict) -> tuple[str, float, str]:
    """(doc_type, confidence, rationale) from extraction signals only."""
    kind, score = fx["kind"], fx["signals"].get("drawing_score", 0)
    scan_kind = (fx.get("scan") or {}).get("kind")
    if scan_kind == "book":  # the person said what it is: that beats any guess
        return "book_pages", 0.9, "Scanned as book pages."
    if scan_kind == "note":
        return "notes", 0.9, "Scanned as notes."
    if scan_kind == "receipt" or scan_kind is None and fx["signals"].get("receipt_score", 0) >= 0.6 and fx.get("receipt") \
            and set(fx["title_block"]) <= set(fx["receipt"]) | {"trip"}:
        how = "Scanned as a receipt" if scan_kind == "receipt" else "Total, date and receipt wording"
        return "receipt", 0.9 if scan_kind == "receipt" else min(0.5 + fx["signals"]["receipt_score"] / 2, 0.95), \
            f"{how} (receipt score {fx['signals'].get('receipt_score', 0)})."
    if kind == "dxf":
        return "engineering_drawing", 0.85, "DXF CAD drawing file."
    if kind == "cad3d":
        return "cad_model", 0.8, "3D CAD exchange format (STEP/IGES)."
    if kind in {"pdf", "text"} and score >= 0.55:
        return "engineering_drawing", min(0.5 + score / 2, 0.95), f"Title block and dimension signals (score {score})."
    if fx["bom"] and kind in {"spreadsheet", "csv"}:
        return "bill_of_materials", 0.8, f"Table with part and quantity columns ({len(fx['bom'])} rows)."
    if kind in {"spreadsheet", "csv"}:
        ts = time_series_signal(fx)
        if ts:
            return "time_series", ts[0], ts[1]
        return "spreadsheet", 0.7, "Tabular data."
    if kind == "text" and fx["ext"] in {".json", ".xml", ".yaml", ".yml", ".log", ".ini", ".cfg"}:
        return "data_file", 0.75, f"Structured data ({fx['ext']})."
    if kind == "image":
        return "image", 0.5, "Image file; a vision model is needed to tell what it shows."
    text = " ".join(e["text"] for e in fx["evidence"][:40])
    hits = len(_TECH_WORDS.findall(text))
    if hits >= 3 or fx["entities"]["standards"]:
        return "technical_document", 0.65, f"Technical vocabulary ({hits} hits) and standards references."
    if kind in {"pdf", "word", "text"}:
        if score >= 0.35:
            return "engineering_drawing", 0.45, f"Some drawing signals (score {score}) but not conclusive."
        return "general_document", 0.55, "Prose document."
    return "unknown", 0.3, "Could not tell from the content."


def time_series_signal(fx: dict) -> tuple[float, str] | None:
    """(confidence, reason) when a table has a date column and numeric measures."""
    try:
        from .forecast.data import Table, detect
    except ImportError:  # numpy not installed: forecasting is unavailable, the rest still works
        return None
    best = None
    for t in fx.get("tables") or []:
        sch = detect(Table(t.get("name", ""), list(t.get("columns") or []), list(t.get("rows") or [])))
        if sch.confidence >= 0.7 and (best is None or sch.confidence > best[0]):
            best = (sch.confidence, sch.reason + ".")
    return best


def _f(fid: str, n: int, severity: str, category: str, title: str, detail: str, evidence: list[str],
       recommendation: str = "") -> dict:
    return {"id": f"{fid}:F{n}", "severity": severity, "category": category, "title": title, "detail": detail,
            "evidence": evidence, "recommendation": recommendation, "origin": "rules"}


def drawing_findings(fx: dict) -> list[dict]:
    fid, tb = fx["file_id"], fx["title_block"]
    out: list[dict] = []
    n = 0
    any_ev = [fx["evidence"][0]["id"]] if fx["evidence"] else []

    def add(*a, **k):
        nonlocal n
        n += 1
        out.append(_f(fid, n, *a, **k))

    missing_req = [f for f in REQUIRED_DRAWING_FIELDS if f not in tb]
    if missing_req:
        add("major", "missing_information", f"Title block is missing {', '.join(missing_req)}",
            "A production drawing should identify itself, its revision, scale, units and date. "
            "These fields were not found in the title block text.", any_ev,
            "Complete the title block before release.")
    has_general = "general_tolerance" in tb or any(
        re.search(r"(?i)ISO\s?2768|general tolerance|unless otherwise specified", e["text"]) for e in fx["evidence"])
    missing_exp = [f for f in EXPECTED_DRAWING_FIELDS if f not in tb]
    if fx["bom"]:
        missing_exp = [f for f in missing_exp if f != "material"]  # assemblies carry material in the BOM
    if has_general:
        missing_exp = [f for f in missing_exp if f != "general_tolerance"]  # stated in the notes instead
    if missing_exp:
        add("minor", "missing_information", f"Title block does not state {', '.join(missing_exp)}",
            "These fields are usually present on released drawings (ISO 7200 / ASME Y14.1).", any_ev)

    # tolerances
    untoleranced = [d for d in fx["dimensions"] if d["type"] in {"linear", "diameter", "radius", "angle"}
                    and not d.get("tolerance") and not d.get("fit")]
    if untoleranced and not has_general:
        add("major", "standards", f"{len(untoleranced)} dimension(s) have no tolerance and no general tolerance is stated",
            "Without a general tolerance note (e.g. ISO 2768-m) these dimensions cannot be inspected.",
            [d["id"] for d in untoleranced[:8]], "Add a general tolerance note or tolerance each dimension.")

    # threads without pitch are fine (coarse); fits need a standard
    fits = [d for d in fx["dimensions"] if d.get("fit")]
    if fits and not any(re.search(r"ISO\s?286", s) for s in fx["entities"]["standards"]):
        add("info", "standards", "Fit tolerances used without referencing ISO 286",
            "Fits such as H7/g6 are defined by ISO 286; referencing it removes ambiguity.", [d["id"] for d in fits[:5]])

    # revision consistency
    rev_tb = tb.get("revision", {}).get("value")
    if fx["revisions"]:
        latest = fx["revisions"][-1]
        ordered = sorted(fx["revisions"], key=lambda r: _rev_key(r["rev"]))
        latest = ordered[-1]
        if rev_tb and _rev_key(rev_tb) != _rev_key(latest["rev"]):
            add("critical", "inconsistency",
                f"Title block says revision {rev_tb} but the revision table goes up to {latest['rev']}",
                "The drawing's current revision is ambiguous. Manufacturing could build to the wrong revision.",
                [tb["revision"]["evidence"], latest["id"]], "Align the title block revision with the revision table.")
        dups = [r for r, c in Counter(r["rev"] for r in fx["revisions"]).items() if c > 1]
        if dups:
            add("major", "inconsistency", f"Revision {', '.join(dups)} appears more than once in the revision table",
                "Each revision letter should appear once.", [r["id"] for r in fx["revisions"] if r["rev"] in dups])
    elif rev_tb and _rev_key(rev_tb) > _rev_key("A"):
        add("minor", "missing_information", f"Revision {rev_tb} but no revision history table found",
            "Changes since the first issue are not described on the drawing.", [tb["revision"]["evidence"]])

    out += bom_findings(fx, start=n)
    return out


def bom_findings(fx: dict, start: int = 0) -> list[dict]:
    fid = fx["file_id"]
    out, n = [], start
    items = [r for r in fx["bom"] if r.get("item")]
    dup_items = [i for i, c in Counter(r["item"] for r in items).items() if c > 1]
    if dup_items:
        n += 1
        out.append(_f(fid, n, "major", "inconsistency", f"Duplicate BOM item number(s): {', '.join(dup_items)}",
                      "Balloon references become ambiguous.", [r["id"] for r in items if r["item"] in dup_items]))
    bad_qty = [r for r in fx["bom"] if r.get("qty") is not None and r["qty"] <= 0]
    if bad_qty:
        n += 1
        out.append(_f(fid, n, "major", "inconsistency", "BOM line(s) with zero or negative quantity",
                      "", [r["id"] for r in bad_qty]))
    no_qty = [r for r in fx["bom"] if r.get("qty") is None]
    if no_qty:
        n += 1
        out.append(_f(fid, n, "minor", "missing_information", f"{len(no_qty)} BOM line(s) have no quantity", "",
                      [r["id"] for r in no_qty[:10]]))
    pn = [r["part_number"] for r in fx["bom"] if r.get("part_number")]
    dup_pn = [p for p, c in Counter(pn).items() if c > 1]
    if dup_pn:
        n += 1
        out.append(_f(fid, n, "minor", "inconsistency", f"Part number listed on several BOM lines: {', '.join(dup_pn[:5])}",
                      "Usually these lines should be merged with a combined quantity.",
                      [r["id"] for r in fx["bom"] if r.get("part_number") in dup_pn][:10]))
    return out


def data_findings(fx: dict, start: int = 0) -> list[dict]:
    """Data-quality checks for tables (spreadsheets, CSV, Word tables)."""
    out, n = [], start
    for t in fx["tables"]:
        prof = t.get("profile") or {}
        ev = [t["id"]] if t.get("id") in {e["id"] for e in fx["evidence"]} else ([fx["evidence"][0]["id"]] if fx["evidence"] else [])
        empty = [c for c, p in prof.items() if p.get("filled", 1) == 0]
        if empty:
            n += 1
            out.append(_f(fx["file_id"], n, "minor", "data_quality", f"{t['name']}: {len(empty)} empty column(s)",
                          "Columns with a header but no values: " + ", ".join(empty[:8]), ev))
        sparse = [c for c, p in prof.items() if 0 < p.get("filled", 1) < 0.5]
        if sparse:
            n += 1
            out.append(_f(fx["file_id"], n, "info", "data_quality", f"{t['name']}: {len(sparse)} column(s) are mostly empty",
                          ", ".join(sparse[:8]), ev))
        mixed = [c for c, p in prof.items() if p.get("mixed_types")]
        if mixed:
            n += 1
            out.append(_f(fx["file_id"], n, "minor", "data_quality", f"{t['name']}: mixed numbers and text in {', '.join(mixed[:5])}",
                          "Numeric columns containing text values often break analysis and imports.", ev))
        if t.get("duplicate_rows"):
            n += 1
            out.append(_f(fx["file_id"], n, "minor", "data_quality", f"{t['name']}: {t['duplicate_rows']} duplicate row(s)",
                          "Identical rows appear more than once.", ev))
    return out


def receipt_findings(fx: dict, start: int = 0, duplicate_of: dict | None = None) -> list[dict]:
    """What a person checking an expense claim would ask about this receipt."""
    from datetime import date

    from .extract.receipts import parse_amount

    fid, tb, out = fx["file_id"], fx["title_block"], []
    first = [fx["evidence"][0]["id"]] if fx["evidence"] else []

    def ev(field: str) -> list[str]:
        return [tb[field]["evidence"]] if tb.get(field, {}).get("evidence") else first

    def add(*a, **k):
        out.append(_f(fid, start + len(out) + 1, *a, **k))

    total = parse_amount(tb.get("total", {}).get("value"))
    if total is None:
        add("major", "receipt", "No total found", "The amount paid could not be read from this receipt.", first,
            "Type the total, or retake the photo flat and in good light.")
    elif total <= 0:
        add("major", "receipt", "Total is zero or negative", f"Total read as {total:.2f}.", ev("total"), "Check the amount.")
    if not tb.get("date"):
        add("minor", "receipt", "No date found", "Expense reports need the date of each receipt.", first, "Type the date.")
    else:
        try:
            d = date.fromisoformat(str(tb["date"]["value"])[:10])
            if d > date.today():
                add("major", "receipt", "Date is in the future", f"Date read as {d.isoformat()}.", ev("date"),
                    "Day and month may be swapped; check the date.")
        except ValueError:
            add("minor", "receipt", "Date not understood", f"“{tb['date']['value']}” is not a date like 2026-12-03.",
                ev("date"), "Use the format YYYY-MM-DD.")
    if not tb.get("currency") or "/" in str(tb["currency"]["value"]):
        add("minor", "receipt", "Currency not certain", "The currency is missing or ambiguous (kr can be DKK, NOK or SEK).",
            ev("currency"), "Pick the currency.")
    tax = parse_amount(tb.get("tax", {}).get("value"))
    if tax is not None and total is not None and tax >= total:
        add("major", "receipt", "Tax is not smaller than the total", f"Tax {tax:.2f}, total {total:.2f}.", ev("tax"),
            "Check which line is the tax.")
    if not tb.get("merchant"):
        add("info", "receipt", "Merchant name not found", "Add who you paid, it helps whoever approves the claim.", first)
    if duplicate_of:
        add("major", "receipt", "This looks like a receipt you already added",
            f"Same merchant, date and total as “{duplicate_of.get('file', '')}” in trip “{duplicate_of.get('trip_name', '')}”.",
            ev("total"), "Reject this one if it is the same receipt, so it is not claimed twice.")
    return out


def cross_file_findings(files: list[dict], start: int = 0) -> list[dict]:
    """Compare a drawing's BOM with a BOM spreadsheet dropped alongside it."""
    out, n = [], start
    drawings = [f for f in files if f.get("doc_type") == "engineering_drawing" and f["bom"]]
    sheets = [f for f in files if f.get("doc_type") == "bill_of_materials"]
    for d in drawings:
        for s in sheets:
            dmap = {r["part_number"]: r for r in d["bom"] if r.get("part_number")}
            smap = {r["part_number"]: r for r in s["bom"] if r.get("part_number")}
            for pn in sorted(set(dmap) - set(smap)):
                n += 1
                out.append(_f("PKG", n, "major", "inconsistency", f"{pn} is on drawing {d['name']} but not in {s['name']}",
                              "Purchasing would not order it.", [dmap[pn]["id"]]))
            for pn in sorted(set(smap) - set(dmap)):
                n += 1
                out.append(_f("PKG", n, "major", "inconsistency", f"{pn} is in {s['name']} but not on drawing {d['name']}",
                              "The BOM lists a part the drawing does not show.", [smap[pn]["id"]]))
            for pn in sorted(set(dmap) & set(smap)):
                a, b = dmap[pn].get("qty"), smap[pn].get("qty")
                if a is not None and b is not None and a != b:
                    n += 1
                    out.append(_f("PKG", n, "critical", "inconsistency", f"Quantity mismatch for {pn}: drawing {a}, BOM {b}",
                                  "The drawing and the purchasing BOM disagree.", [dmap[pn]["id"], smap[pn]["id"]],
                                  "Confirm the correct quantity and update the other document."))
    return out


def history_findings(fx: dict, graph, start: int = 0) -> list[dict]:
    """Compare with what the knowledge graph already knows (earlier drops)."""
    out, n = [], start
    dn = fx["title_block"].get("drawing_number", {}).get("value")
    rev = fx["title_block"].get("revision", {}).get("value")
    if not (graph and dn and rev):
        return out
    known = graph.revisions_of(dn)
    for k in known:
        krev = k["props"].get("rev") or k["label"].split(" rev ")[-1]
        if k.get("file") == fx["name"] and krev == rev:
            continue
        if krev == rev and k.get("props", {}).get("sha256") not in (None, fx["sha256"]):
            n += 1
            out.append(_f(fx["file_id"], n, "critical", "inconsistency",
                          f"Two different files claim to be {dn} revision {rev}",
                          f"{k.get('file')} was received earlier with the same drawing number and revision but different "
                          "content. One of them was changed without a revision bump.",
                          [fx["title_block"]["revision"]["evidence"]], "Issue a new revision for the changed file."))
    higher = [k for k in known if _rev_key(k["props"].get("rev", "")) > _rev_key(rev)]
    if higher:
        n += 1
        out.append(_f(fx["file_id"], n, "major", "inconsistency",
                      f"Older revision received: {dn} rev {rev}, but rev {higher[-1]['props'].get('rev')} is already known",
                      f"Seen earlier in {higher[-1].get('file')}. This file may be superseded.",
                      [fx["title_block"]["revision"]["evidence"]]))
    return out


def _rev_key(rev: str) -> tuple:
    rev = (rev or "").strip().upper()
    if rev.isdigit():
        return (1, int(rev), "")
    m = re.fullmatch(r"([A-Z]+)(\d*)", rev)
    if m:
        letters = 0
        for ch in m.group(1):
            letters = letters * 26 + (ord(ch) - 64)
        return (2, letters, m.group(2))
    return (0, 0, rev)


def graph_facts(fx: dict) -> list[dict]:
    """Deterministic facts for the knowledge graph, each with its citation."""
    facts: list[dict] = []
    from .graph_build import doc_label

    name = fx["name"]
    doc = ("document", doc_label(fx))
    tb = fx["title_block"]

    def fact(src, rel, dst, loc="", snippet="", props=None):
        facts.append({"src_type": src[0], "src": src[1], "rel": rel, "dst_type": dst[0], "dst": dst[1],
                      "file": name, "loc": loc, "snippet": snippet, "props": props or {}})

    dn = tb.get("drawing_number", {}).get("value") or tb.get("part_number", {}).get("value")
    if dn and fx.get("doc_type") in {"engineering_drawing", "cad_model"}:
        drawing = ("drawing", dn)
        fact(doc, "is_drawing", drawing, tb.get("drawing_number", tb.get("part_number", {})).get("loc", ""))
        if tb.get("title"):
            fact(drawing, "titled", ("concept", tb["title"]["value"]), tb["title"]["loc"])
        if tb.get("revision"):
            rev = tb["revision"]["value"]
            fact(drawing, "has_revision", ("revision", f"{dn} rev {rev}"), tb["revision"]["loc"],
                 props={"rev": rev, "sha256": fx["sha256"]})
        for m in fx["entities"]["materials"][:5]:
            fact(drawing, "made_of", ("material", m), tb.get("material", {}).get("loc", ""))
        for s in fx["entities"]["standards"][:10]:
            fact(drawing, "references_standard", ("standard", s))
        for r in fx["bom"]:
            if r.get("part_number"):
                fact(drawing, "contains_part", ("part", r["part_number"]), r.get("loc", ""),
                     f"item {r.get('item')} {r.get('description') or ''} qty {r.get('qty')}", {"qty": r.get("qty")})
    else:
        for r in fx["bom"]:
            if r.get("part_number"):
                fact(doc, "lists_part", ("part", r["part_number"]), r.get("loc", ""),
                     f"{r.get('description') or ''} qty {r.get('qty')}", {"qty": r.get("qty")})
        for s in fx["entities"]["standards"][:10]:
            fact(doc, "references_standard", ("standard", s))
        for m in fx["entities"]["materials"][:5]:
            fact(doc, "mentions_material", ("material", m))
        bom_pns = {r.get("part_number") for r in fx["bom"]}
        for pn in fx["entities"]["part_numbers"][:20]:
            if pn not in bom_pns:
                fact(doc, "mentions", ("part", pn))
    return facts
