"""Reviewer accuracy benchmark: small engineering packages with planted mistakes.

Every case is a folder Studio processes as one job. ``EXPECTED`` lists the mistakes planted in it; each is
matched to a finding when every regular expression in ``match`` is found in the finding's title, detail or
recommendation. Clean cases have no mistakes, so anything reported there (above "info") is a false alarm.

Some mistakes are the kind the rule checker catches (revision mismatch, BOM quantity); others need reading
and judgement (a material that contradicts the revision history, a spec the BOM does not follow). The second
kind is where an agent earns its cost. All data is fictitious.
"""
from __future__ import annotations

import copy
from pathlib import Path

from m2lab.samples import _border, _dim_h, _title_block

# ── the clean package ───────────────────────────────────────────────────────
BRACKET = {
    "rev": "C",
    "revisions": [("A", "FIRST ISSUE", "2026-03-02", "JS"), ("B", "HOLE PITCH 170 TO 180", "2026-06-18", "JS"),
                  ("C", "MATERIAL CHANGED TO S355JR", "2026-10-07", "AK")],
    "material": "S355JR",
    "approved": "M. LEE",
    "notes": ["1. BREAK ALL SHARP EDGES 0.5 x 45°.", "2. DEBURR ALL HOLES.",
              "3. HOT DIP GALVANISE PER ISO 1461 AFTER MACHINING.", "4. GENERAL TOLERANCES ISO 2768-m.",
              "5. FITS PER ISO 286."],
}

PUMP_BOM = [("1", "AC-2001", "PUMP HOUSING EN-GJL-250", "EN-GJL-250", 1), ("2", "AC-1042", "MOUNTING BRACKET", "S355JR", 2),
            ("3", "AC-1050", "DRIVE SHAFT", "42CrMo4", 1), ("4", "ISO-4017-M8x30", "HEX BOLT M8x30 8.8", "Steel 8.8", 8),
            ("5", "SKF-6205-2RS", "DEEP GROOVE BALL BEARING", "Bearing steel", 2)]

SPEC = ["The pump shall deliver 12 m3/h at 32 m head.",
        "Drawings shall follow ISO 128 and ISO 7200 and state general tolerances per ISO 2768-m.",
        "Bracket AC-1042 shall be hot dip galvanised per ISO 1461.",
        "Shaft AC-1050 material shall be 42CrMo4, quenched and tempered.",
        "Bearings shall be SKF-6205-2RS.",
        "Each delivery shall include a material certificate EN 10204 3.1."]


def bracket_pdf(path: Path, p: dict) -> None:
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.pdfgen import canvas

    W, H = landscape(A3)
    c = canvas.Canvas(str(path), pagesize=(W, H))
    c.setTitle("AC-1042 Mounting bracket")
    _border(c, W, H)
    c.rect(140, 330, 420, 220)
    for hx in (200, 500):
        c.circle(hx, 440, 18)
    c.circle(350, 440, 40)
    _dim_h(c, 140, 560, 590, "240 ±0.2")
    _dim_h(c, 200, 500, 300, "180")
    c.setFont("Helvetica", 8)
    c.drawString(372, 470, "Ø40 H7")
    c.drawString(222, 465, "2x Ø12 ±0.1")
    c.drawString(560, 330, "4x M8")
    c.rect(680, 330, 30, 220)
    _dim_h(c, 680, 710, 590, "10")
    c.drawString(720, 440, "Ra 1.6")
    c.setFont("Helvetica-Bold", 9)
    c.drawString(140, 210, "NOTES")
    c.setFont("Helvetica", 8)
    for i, n in enumerate(p["notes"]):
        c.drawString(140, 196 - i * 12, n)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(820, 760, "REV    DESCRIPTION                          DATE          BY")
    c.setFont("Helvetica", 8)
    for i, (r, d, dt, by) in enumerate(p["revisions"]):
        c.drawString(820, 746 - i * 12, f"{r}      {d:<36} {dt}    {by}")
    _title_block(c, 820, 40, 330, [
        ("DRAWING NO", "AC-1042"), ("TITLE", "MOUNTING BRACKET"), ("REV", p["rev"]), ("SCALE", "1:2"),
        ("MATERIAL", p["material"]), ("SHEET", "1 OF 1"), ("DATE", p["revisions"][-1][2]), ("UNITS", "MM"),
        ("DRAWN", "J. SILVA"), ("APPROVED", p["approved"]), ("PROJECTION", "THIRD ANGLE"), ("SIZE", "A3"),
    ])
    c.showPage()
    c.save()


def assembly_pdf(path: Path, bom: list) -> None:
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.pdfgen import canvas

    W, H = landscape(A3)
    c = canvas.Canvas(str(path), pagesize=(W, H))
    c.setTitle("AC-2000 Pump assembly")
    _border(c, W, H)
    c.circle(330, 450, 120)
    c.circle(330, 450, 40)
    c.rect(450, 420, 260, 60)
    c.setFont("Helvetica", 8)
    c.drawString(160, 230, "TIGHTEN M8 BOLTS TO 25 Nm. ALL DIMENSIONS IN MM UNLESS OTHERWISE SPECIFIED.")
    c.drawString(160, 218, "GENERAL TOLERANCES ISO 2768-m. SHAFT FIT Ø25 H7/g6 PER ISO 286.")
    c.setFont("Helvetica-Bold", 8)
    c.drawString(820, 520, "ITEM   PART NO        DESCRIPTION                  QTY")
    c.setFont("Helvetica", 8)
    for i, (it, pn, d, _mat, q) in enumerate(bom):
        c.drawString(820, 506 - i * 12, f"{it:<6} {pn:<16} {d:<30} {q}")
    _title_block(c, 820, 40, 330, [
        ("DRAWING NO", "AC-2000"), ("TITLE", "CENTRIFUGAL PUMP ASSEMBLY"), ("REV", "A"), ("SCALE", "1:5"),
        ("SHEET", "1 OF 1"), ("DATE", "2026-11-20"), ("UNITS", "MM"), ("PROJECTION", "THIRD ANGLE"),
        ("DRAWN", "A. KOVAC"), ("APPROVED", "M. LEE"),
    ])
    c.showPage()
    c.save()


def bom_xlsx(path: Path, bom: list) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "BOM"
    ws.append(["Item", "Part No", "Description", "Material", "Qty"])
    for it, pn, d, mat, q in bom:
        ws.append([int(it), pn, d.title(), mat, q])
    wb.save(path)


def spec_docx(path: Path, reqs: list[str]) -> None:
    import docx

    d = docx.Document()
    d.add_heading("Technical specification TS-2000: centrifugal pump assembly", 1)
    d.add_heading("Requirements", 2)
    for t in reqs:
        d.add_paragraph(t, style="List Number")
    d.save(path)


def _pump(folder: Path, drawing_bom=None, sheet_bom=None, spec=None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    assembly_pdf(folder / "AC-2000_pump-assembly.pdf", drawing_bom or PUMP_BOM)
    bom_xlsx(folder / "AC-2000_purchasing-BOM.xlsx", sheet_bom or PUMP_BOM)
    spec_docx(folder / "TS-2000_pump-specification.docx", spec or SPEC)


def _bracket(folder: Path, **change) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    p = copy.deepcopy(BRACKET)
    p.update(change)
    bracket_pdf(folder / "AC-1042_mounting-bracket.pdf", p)


def _swap(bom, part, **change):
    out = []
    for row in bom:
        it, pn, d, mat, q = row
        if pn == part:
            it, pn, d, mat, q = (change.get("item", it), change.get("pn", pn), change.get("desc", d),
                                 change.get("material", mat), change.get("qty", q))
        out.append((it, pn, d, mat, q))
    return out


# ── the cases ───────────────────────────────────────────────────────────────
# kind: "rule" = the rule checker should find it without AI; "judgement" = needs reading and reasoning
CASES = [
    {"id": "bracket-clean", "build": lambda f: _bracket(f), "expected": []},
    {"id": "bracket-revision", "build": lambda f: _bracket(f, rev="B"), "expected": [
        {"id": "rev-mismatch", "kind": "rule", "what": "Title block revision B, revision table goes up to C",
         "match": [r"\brev", r"\bB\b", r"\bC\b"]}]},
    {"id": "bracket-material", "build": lambda f: _bracket(f, material="S235JR"), "expected": [
        {"id": "material-vs-history", "kind": "judgement",
         "what": "Title block material S235JR, but revision C says the material changed to S355JR",
         "match": [r"S235", r"S355"]}]},
    {"id": "bracket-unapproved", "build": lambda f: _bracket(f, approved="-"), "expected": [
        {"id": "not-approved", "kind": "rule", "what": "The APPROVED field is empty ('-') on a revision C drawing",
         "match": [r"approv|sign"]}]},
    {"id": "bracket-no-tolerance",
     "build": lambda f: _bracket(f, notes=[n for n in BRACKET["notes"] if "2768" not in n]), "expected": [
        {"id": "no-general-tolerance", "kind": "rule", "what": "Untoleranced dimensions and no general tolerance note",
         "match": [r"toleranc"]}]},
    {"id": "pump-clean", "build": lambda f: _pump(f), "expected": []},
    {"id": "pump-quantity", "build": lambda f: _pump(f, sheet_bom=_swap(PUMP_BOM, "AC-1042", qty=4)), "expected": [
        {"id": "qty-mismatch", "kind": "rule", "what": "Bracket AC-1042: drawing says 2, purchasing BOM says 4",
         "match": [r"AC-1042", r"\b2\b", r"\b4\b"]}]},
    {"id": "pump-missing-bearing",
     "build": lambda f: _pump(f, sheet_bom=[r for r in PUMP_BOM if r[1] != "SKF-6205-2RS"]), "expected": [
        {"id": "bearing-not-ordered", "kind": "rule", "what": "Bearing SKF-6205-2RS is on the drawing but not in the BOM",
         "match": [r"6205"]}]},
    {"id": "pump-shaft-material",
     "build": lambda f: _pump(f, sheet_bom=_swap(PUMP_BOM, "AC-1050", material="C45")), "expected": [
        {"id": "shaft-material-vs-spec", "kind": "judgement",
         "what": "BOM lists shaft AC-1050 in C45; the specification requires 42CrMo4",
         "match": [r"C45", r"42CrMo4"]}]},
    {"id": "pump-bearing-vs-spec",
     "build": lambda f: _pump(f, drawing_bom=_swap(PUMP_BOM, "SKF-6205-2RS", pn="SKF-6204-2RS"),
                              sheet_bom=_swap(PUMP_BOM, "SKF-6205-2RS", pn="SKF-6204-2RS")), "expected": [
        {"id": "bearing-vs-spec", "kind": "judgement",
         "what": "Drawing and BOM both use SKF-6204-2RS; the specification requires SKF-6205-2RS",
         "match": [r"6204", r"6205"]}]},
]


def build(target: Path, only: list[str] | None = None) -> list[tuple[dict, Path]]:
    import logging

    logging.getLogger("ezdxf").setLevel(logging.ERROR)
    out = []
    for case in CASES:
        if only and case["id"] not in only:
            continue
        folder = Path(target) / case["id"]
        case["build"](folder)
        out.append((case, folder))
    return out
