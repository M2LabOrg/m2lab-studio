"""Deterministic parsers for engineering content in plain text.

These run on every text-bearing file, whatever its type. They are the
"extraction first" layer: cheap, offline, repeatable, and they give the agent
evidence IDs to cite. The agent then corrects and extends them.

Input is a list of ``(line_text, location_label)`` pairs so every hit keeps a
citation such as ``page 1`` or ``sheet BOM, row 4``.
"""

from __future__ import annotations

import re
from typing import Iterable

Line = tuple[str, str]

# ── Title block ─────────────────────────────────────────────────────────────
# field -> label patterns (matched case-insensitively at a word boundary)
TITLE_BLOCK_LABELS: dict[str, list[str]] = {
    "drawing_number": [r"DRAWING\s*(?:NO|NUMBER|NR|#)\.?", r"DWG\.?\s*(?:NO|NUMBER|#)\.?", r"DOC(?:UMENT)?\s*NO\.?"],
    "part_number": [r"PART\s*(?:NO|NUMBER|#)\.?", r"P/N"],
    "title": [r"TITLE"],
    "revision": [r"REV(?:ISION)?\.?(?!\s*(?:HISTORY|BLOCK|TABLE|DESCRIPTION))"],
    "scale": [r"SCALE"],
    "sheet": [r"SHEET"],
    "size": [r"(?:SHEET\s+)?SIZE", r"FORMAT"],
    "date": [r"DATE"],
    "material": [r"MATERIAL", r"MATL\.?"],
    "finish": [r"FINISH", r"SURFACE\s+TREATMENT", r"COATING"],
    "units": [r"UNITS", r"DIMENSIONS\s+(?:ARE\s+)?IN"],
    "projection": [r"PROJECTION"],
    "general_tolerance": [r"GENERAL\s+TOLERANCES?", r"UNLESS\s+OTHERWISE\s+(?:SPECIFIED|STATED)[^:]*TOLERANCES?", r"TOLERANCES?"],
    "weight": [r"WEIGHT", r"MASS"],
    "drawn_by": [r"DRAWN(?:\s+BY)?", r"DESIGNED(?:\s+BY)?", r"AUTHOR"],
    "checked_by": [r"CHECKED(?:\s+BY)?"],
    "approved_by": [r"APPROVED(?:\s+BY)?", r"APPR\.?"],
    "company": [r"COMPANY", r"CLIENT", r"OWNER"],
}

# Fields that a production drawing is normally expected to carry.
REQUIRED_DRAWING_FIELDS = ["drawing_number", "title", "revision", "scale", "units", "date"]
EXPECTED_DRAWING_FIELDS = ["material", "projection", "general_tolerance", "drawn_by", "approved_by", "sheet"]

_LABEL_RES = {
    f: [re.compile(rf"(?i)(?:^|[\s|])({p})(?![A-Za-z])\s*[:=]?\s*(.*)$") for p in pats]
    for f, pats in TITLE_BLOCK_LABELS.items()
}


def _clean_value(v: str) -> str:
    v = v.strip().strip("|:;=").strip()
    # stop at the next label on the same line ("SCALE 1:2   SHEET 1 OF 2")
    stop = re.search(r"\s{2,}|\s\|\s", v)
    if stop:
        v = v[: stop.start()]
    return v.strip()[:120]


def parse_title_block(lines: list[Line], loose: bool = True) -> dict[str, dict]:
    """Return ``{field: {"value", "loc", "line"}}`` for labels found in the text.

    Two passes: explicit ``LABEL: value`` pairs first, then looser matches
    (label followed by a value, or a value on the next line).
    """
    found: dict[str, dict] = {}
    usable = [(i, t, loc) for i, (t, loc) in enumerate(lines)
              if not (_BOM_HEADER.search(t) or _REV_HEADER.search(t) or _BOM_ROW.match(t))]
    for strict in ((True, False) if loose else (True,)):
        for idx, text, loc in usable:
            for seg in re.split(r"\s{3,}|\s\|\s|\t", text):
                if strict and ":" not in seg:
                    continue
                for field, regexes in _LABEL_RES.items():
                    if field in found:
                        continue
                    for rx in regexes:
                        m = rx.search(seg)
                        if not m:
                            continue
                        if strict and not re.match(r"\s*:", seg[m.end(1):]):
                            continue
                        value = _clean_value(m.group(2))
                        if not value and not strict and idx + 1 < len(lines):
                            nxt = lines[idx + 1][0].strip()
                            if nxt and len(nxt) < 60 and not any(r.search(nxt) for rs in _LABEL_RES.values() for r in rs):
                                value = _clean_value(nxt)
                        if value and _plausible(field, value, strict):
                            found[field] = {"value": value, "loc": loc, "line": text.strip()[:200]}
                            break
    return found


def _plausible(field: str, value: str, strict: bool = True) -> bool:
    v = value.upper()
    if v.strip() in {"-", "--", "N/A", "NA", "TBD", "?"}:
        return False
    if not strict and (value.rstrip().endswith(".") or len(value.split()) > 4):
        return False
    if field == "scale":
        return bool(re.search(r"\d+\s*[:/]\s*\d+|NTS|NOT TO SCALE|FULL", v))
    if field == "revision":
        return bool(re.fullmatch(r"[A-Z]{1,2}|\d{1,3}|[A-Z]\d{1,2}|P\d{1,2}|[0-9]{1,2}\.[0-9]{1,2}", value.strip()))
    if field == "sheet":
        return bool(re.search(r"\d", v))
    if field == "date":
        return bool(re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}\s+[A-Z]{3}", v))
    if field == "units":
        return bool(re.search(r"\b(MM|MILLIMET|INCH|IN\b|M\b|METRE|METER)", v))
    if field == "projection":
        return bool(re.search(r"FIRST|THIRD|1ST|3RD|ISO\s*E|ISO\s*A", v))
    if field == "general_tolerance":
        return bool(re.search(r"ISO\s*2768|±|\+/-|ASME|DIN\s*7168|ISO\s*8015|\d", v))
    return len(value) >= 1


# ── Dimensions ──────────────────────────────────────────────────────────────
_NUM = r"\d+(?:[.,]\d+)?"
_TOL = rf"(?:\s*(?:±|\+/-|\+-)\s*(?P<pm>{_NUM})|\s*\+(?P<up>{_NUM})\s*/?\s*-(?P<lo>{_NUM}))?"
_FIT = r"(?:\s*(?P<fit>[A-H]|[a-h]|JS|js|[k-n]|[p-z]|[K-N]|[P-Z])(?P<grade>\d{1,2})\b)?"

DIM_PATTERNS = [
    ("diameter", re.compile(rf"(?:Ø|⌀|∅|DIA\.?\s*)\s*(?P<nom>{_NUM}){_FIT}{_TOL}")),
    ("thread", re.compile(rf"\bM(?P<nom>\d{{1,3}}(?:\.\d+)?)(?:\s*[x×X]\s*(?P<pitch>{_NUM}))?(?:\s*-\s*\d[gGhH])?\b")),
    ("radius", re.compile(rf"(?<![A-Z0-9])R\s?(?P<nom>{_NUM}){_TOL}\b")),
    ("angle", re.compile(rf"(?P<nom>{_NUM})\s*°(?![CF])(?!\s*[CF]\b){_TOL}")),
    ("chamfer", re.compile(rf"(?P<nom>{_NUM})\s*[x×X]\s*45\s*°")),
    ("linear", re.compile(rf"(?<![\w.Ø⌀∅])(?P<nom>{_NUM})(?:\s*(?:±|\+/-)\s*(?P<pm>{_NUM})|\s*\+(?P<up>{_NUM})\s*/?\s*-(?P<lo>{_NUM}))")),
    ("fit", re.compile(rf"(?<![\w.Ø⌀∅])(?P<nom>{_NUM})\s?(?P<fit>H|h|G|g|F|f|JS|js|k|m|n|p)(?P<grade>[5-9]|1[01])\b")),
]
SURFACE_RE = re.compile(r"\bRa\s*(?P<nom>\d+(?:[.,]\d+)?)")


def _f(v: str | None) -> float | None:
    if v is None:
        return None
    try:
        return float(v.replace(",", "."))
    except ValueError:
        return None


def parse_dimensions(lines: list[Line]) -> list[dict]:
    dims: list[dict] = []
    seen: set[tuple] = set()
    for text, loc in lines:
        taken: list[tuple[int, int]] = []
        for dtype, rx in DIM_PATTERNS:
            for m in rx.finditer(text):
                if any(a <= m.start() < b for a, b in taken):
                    continue
                gd = m.groupdict()
                nom = _f(gd.get("nom"))
                if nom is None:
                    continue
                if dtype == "linear" and not (gd.get("pm") or gd.get("up")):
                    continue
                tol = None
                if gd.get("pm"):
                    tol = f"±{gd['pm']}"
                elif gd.get("up"):
                    tol = f"+{gd['up']}/-{gd['lo']}"
                fit = (gd.get("fit") or "") + (gd.get("grade") or "") if gd.get("fit") else None
                key = (dtype, nom, tol, fit, loc, m.group(0).strip())
                if key in seen:
                    continue
                seen.add(key)
                taken.append((m.start(), m.end()))
                dims.append({
                    "type": dtype,
                    "nominal": nom,
                    "tolerance": tol,
                    "fit": fit,
                    "pitch": _f(gd.get("pitch")) if dtype == "thread" else None,
                    "text": m.group(0).strip(),
                    "loc": loc,
                })
        for m in SURFACE_RE.finditer(text):
            dims.append({"type": "surface_roughness", "nominal": _f(m.group("nom")), "tolerance": None,
                         "fit": None, "pitch": None, "text": m.group(0), "loc": loc})
    return dims


# ── Tables inside text: BOM and revision history ────────────────────────────
_BOM_HEADER = re.compile(r"(?i)\b(ITEM|POS\.?|NO\.?)\b.*\b(QTY|QUANTITY|QTE|PCS)\b")
_BOM_ROW = re.compile(
    r"^\s*(?P<item>\d{1,3})[\s|]+(?P<pn>[A-Z0-9][A-Z0-9\-_./]{2,})[\s|]+(?P<desc>.+?)[\s|]+(?P<qty>\d{1,5})\s*(?:\|\s*)?$",
    re.IGNORECASE,
)
_REV_HEADER = re.compile(r"(?i)\bREV(?:ISION)?\b.*\b(DESCRIPTION|CHANGE|ECO|ECN)\b")
_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})"
_REV_ROW = re.compile(
    rf"^\s*(?P<rev>[A-Z]{{1,2}}|\d{{1,2}}|P\d{{1,2}})[\s|]+(?P<desc>.+?)[\s|]+(?P<date>{_DATE})(?:[\s|]+(?P<by>[A-Za-z.]{{1,12}}))?\s*\|?\s*$"
)

KNOWN_MATERIALS = re.compile(
    r"(?i)\b(AISI\s?\d{3}L?|SS\s?\d{3}L?|A[24]-70|EN\s?AW-?\d{4}(?:-T\d+)?|\d{4}-T\d{1,2}|AL(?:UMINI?UM)?\s?\d{4}"
    r"|S235\w*|S275\w*|S355\w*|C45E?|42CrMo4|34CrNiMo6|1\.\d{4}|PEEK|POM(?:-[CH])?|PA6{1,2}|PTFE|UHMW-?PE|ABS|PC"
    r"|BRASS|BRONZE|CW\d{3}[A-Z]|GRAY\s?IRON|EN-GJL-\d{3}|EN-GJS-\d{3}-\d{1,2}|TI-?6AL-?4V|INCONEL\s?\d{3})\b"
)
STANDARD_RE = re.compile(
    r"\b(ISO\s?\d{3,5}(?:-\d+)*(?:-[a-z]{1,2})?|DIN\s?\d{3,5}(?:-\d+)?|EN\s?\d{3,5}(?:-\d+)*|ASME\s?Y14\.\d+[A-Z]?(?:-\d{4})?"
    r"|ASME\s?B\d+(?:\.\d+)*|ANSI\s?[A-Z]?\d+(?:\.\d+)*|BS\s?\d{3,5}(?:-\d+)?|ASTM\s?[A-Z]\d{1,4}|JIS\s?[A-Z]\s?\d{4}"
    r"|API\s?\d{1,4}[A-Z]?|IEC\s?\d{4,5}(?:-\d+)*)"
)
PART_NUMBER_RE = re.compile(r"\b([A-Z]{2,5}-\d{3,6}(?:-[A-Z0-9]{1,4})?)\b")


def parse_bom(lines: list[Line]) -> list[dict]:
    rows: list[dict] = []
    in_table = False
    for text, loc in lines:
        if _BOM_HEADER.search(text):
            in_table = True
            continue
        if not in_table:
            continue
        m = None
        for cand in [text] + [text[g.end():] for g in re.finditer(r"\s{6,}", text)]:
            m = _BOM_ROW.match(cand)
            if m:
                break
        if m:
            desc = m.group("desc").strip(" |")
            material = None
            mm = KNOWN_MATERIALS.search(desc)
            if mm:
                material = mm.group(0)
            rows.append({
                "item": m.group("item"),
                "part_number": m.group("pn"),
                "description": desc,
                "material": material,
                "qty": int(m.group("qty")),
                "loc": loc,
            })
        elif rows and (not text.strip() or _REV_HEADER.search(text)):
            in_table = False
    return rows


def parse_revisions(lines: list[Line]) -> list[dict]:
    revs: list[dict] = []
    in_table = False
    for text, loc in lines:
        if _REV_HEADER.search(text):
            in_table = True
            continue
        if not in_table:
            continue
        m = None
        for cand in [text] + [text[g.end():] for g in re.finditer(r"\s{6,}", text)]:
            m = _REV_ROW.match(cand)
            if m:
                break
        if m:
            revs.append({
                "rev": m.group("rev"),
                "description": m.group("desc").strip(" |"),
                "date": m.group("date"),
                "by": (m.group("by") or "").strip() or None,
                "loc": loc,
            })
        elif revs and (not text.strip() or _BOM_HEADER.search(text)):
            in_table = False
    return revs


def parse_notes(lines: list[Line]) -> list[dict]:
    notes: list[dict] = []
    in_notes = False
    for text, loc in lines:
        t = text.strip()
        if re.match(r"(?i)^(GENERAL\s+)?NOTES?\s*:?\s*$", t):
            in_notes = True
            continue
        if in_notes:
            m = re.match(r"^\s*(\d{1,2})[.)]\s+(.+)$", t)
            if m:
                notes.append({"number": int(m.group(1)), "text": m.group(2).strip(), "loc": loc})
            elif notes and not t:
                in_notes = False
    return notes


def find_entities(text: str) -> dict[str, list[str]]:
    def uniq(xs: Iterable[str]) -> list[str]:
        out, seen = [], set()
        for x in xs:
            k = re.sub(r"\s+", " ", x.strip()).upper()
            if k and k not in seen:
                seen.add(k)
                out.append(re.sub(r"\s+", " ", x.strip()))
        return out

    standards = uniq(m.group(0) for m in STANDARD_RE.finditer(text))
    materials = uniq(m.group(0) for m in KNOWN_MATERIALS.finditer(text))
    pns = uniq(m.group(1) for m in PART_NUMBER_RE.finditer(text))
    # drop fragments of longer identifiers ("GJL-250" inside "EN-GJL-250", "ISO-4017" inside "ISO-4017-M8x30")
    longer = pns + materials + standards
    pns = [p for p in pns if not any(p != o and p.upper() in o.upper() for o in longer)]
    return {"standards": standards, "materials": materials, "part_numbers": pns}


# ── "Is this a drawing?" signal ─────────────────────────────────────────────
DRAWING_KEYWORDS = re.compile(
    r"(?i)\b(SCALE|SHEET\s+\d+\s+OF\s+\d+|THIRD\s+ANGLE|FIRST\s+ANGLE|PROJECTION|DRAWN|CHECKED|APPROVED|TOLERANC|"
    r"UNLESS\s+OTHERWISE|DWG|REVISION|SECTION\s+[A-Z]-[A-Z]|DETAIL\s+[A-Z]|DEBURR|BREAK\s+(?:ALL\s+)?SHARP)\b"
)


def drawing_score(title_block: dict, dims: list, text: str, words: int) -> float:
    """0..1 heuristic: how much this looks like an engineering drawing."""
    score = 0.0
    score += min(len(title_block), 8) / 8 * 0.4
    score += min(len(dims), 10) / 10 * 0.3
    score += min(len(DRAWING_KEYWORDS.findall(text)), 6) / 6 * 0.2
    # drawings are sparse: little running prose per page
    if words and words < 900:
        score += 0.1
    return round(min(score, 1.0), 2)
