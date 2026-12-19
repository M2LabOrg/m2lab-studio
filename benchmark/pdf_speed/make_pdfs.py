"""Build the three test PDFs for the PDF speed benchmark: a fictitious pump station specification of 5, 30 and
100 pages. Every page has a numbered heading, requirement paragraphs, and on most pages a table or a formula,
so the layout reader has real work to do. All text is made up here: no personal data, no third-party copyright.

    python benchmark/pdf_speed/make_pdfs.py [folder]      # default: benchmark/pdf_speed/pdfs
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

SIZES = {"short": 5, "medium": 30, "long": 100}

TOPICS = ["Pump casing", "Impeller", "Drive shaft", "Mechanical seal", "Bearings", "Baseplate", "Coupling",
          "Motor", "Variable speed drive", "Suction pipework", "Discharge pipework", "Check valve", "Isolation valves",
          "Pressure instruments", "Flow meter", "Control panel", "Cabling", "Earthing", "Corrosion protection",
          "Painting", "Noise", "Vibration", "Lifting points", "Factory acceptance test", "Site acceptance test",
          "Documentation", "Spare parts", "Training", "Maintenance access", "Commissioning"]
MATERIALS = ["EN-GJL-250", "EN-GJS-400-15", "1.4401 (316)", "1.4462 duplex", "42CrMo4", "S355JR", "CuSn10"]
STANDARDS = ["ISO 9906 grade 2B", "ISO 5199", "EN 809", "ISO 21940-11 G2.5", "ISO 10816-7", "IEC 60034-30-1 IE4",
             "ISO 12944 C4-H", "EN 1092-1 PN16", "ISO 2768-m", "EN 10204 3.1", "ISO 1461"]
VERBS = ["shall be designed for", "shall be rated for", "shall be tested at", "shall be verified against",
         "shall be supplied with", "shall be documented according to"]


def _para(rng: random.Random, topic: str) -> str:
    s = []
    for _ in range(rng.randint(4, 6)):
        kind = rng.randint(0, 3)
        if kind == 0:
            s.append(f"The {topic.lower()} {rng.choice(VERBS)} a duty flow of {rng.randint(80, 420)} m3/h at "
                     f"{rng.randint(18, 64)} m total head, with a minimum continuous flow of {rng.randint(20, 35)} % of the "
                     "best efficiency point.")
        elif kind == 1:
            s.append(f"Wetted parts of the {topic.lower()} shall be made of {rng.choice(MATERIALS)} and comply with "
                     f"{rng.choice(STANDARDS)}; a material certificate EN 10204 3.1 shall be issued for each heat.")
        elif kind == 2:
            s.append(f"The supplier shall state the {topic.lower()} design life in hours (at least {rng.choice([25, 40, 50])} 000 h "
                     f"L10) and the maximum allowable working pressure, which shall not be less than {rng.randint(10, 25)} bar.")
        else:
            s.append(f"Any deviation from this clause for the {topic.lower()} shall be listed in the deviation schedule "
                     f"with the reason, the proposed alternative and its effect on the guaranteed efficiency of "
                     f"{rng.randint(78, 88)} %.")
    return " ".join(s)


def build(path: Path, pages: int, seed: int = 7) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    rng = random.Random(seed + pages)
    st = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=22 * mm, rightMargin=22 * mm, topMargin=20 * mm,
                            bottomMargin=20 * mm, title=f"TS-4100 Pump station specification ({pages} pages)",
                            author="M2Lab Studio benchmark (fictitious)")

    def footer(c, d):
        c.setFont("Helvetica", 8)
        c.drawString(22 * mm, 10 * mm, "TS-4100 Pump station specification · Fictitious test document")
        c.drawRightString(A4[0] - 22 * mm, 10 * mm, f"Page {d.page} of {pages}")

    story = []
    for p in range(1, pages + 1):
        topic = TOPICS[(p - 1) % len(TOPICS)]
        story.append(Paragraph(f"{p}. {topic}", st["Heading2"]))
        story.append(Paragraph(_para(rng, topic), st["BodyText"]))
        story.append(Spacer(1, 4 * mm))
        if p % 3 == 1:
            rows = [["Item", "Parameter", "Value", "Unit", "Standard"]]
            for i in range(1, rng.randint(5, 8)):
                rows.append([f"{p}.{i}", rng.choice(["Flow", "Head", "Pressure", "Speed", "Power", "Temperature"]),
                             str(rng.randint(10, 990)), rng.choice(["m3/h", "m", "bar", "rpm", "kW", "°C"]),
                             rng.choice(STANDARDS)])
            t = Table(rows, colWidths=[16 * mm, 32 * mm, 22 * mm, 18 * mm, 70 * mm])
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                                   ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
            story.append(t)
        elif p % 3 == 2:
            story.append(Paragraph(f"The hydraulic power is P = ρ · g · Q · H / η, with ρ = 1000 kg/m3, g = 9.81 m/s2, "
                                   f"Q = {rng.randint(80, 420)} m3/h and η = 0.{rng.randint(70, 88)}.", st["BodyText"]))
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(_para(rng, topic), st["BodyText"]))
        story.append(PageBreak())
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def main(argv=None) -> int:
    out = Path((argv or sys.argv[1:] or [str(Path(__file__).parent / "pdfs")])[0])
    out.mkdir(parents=True, exist_ok=True)
    from pypdf import PdfReader

    for name, n in SIZES.items():
        path = out / f"TS-4100_{name}_{n}p.pdf"
        build(path, n)
        print(f"{path.name}: {len(PdfReader(str(path)).pages)} pages, {path.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
