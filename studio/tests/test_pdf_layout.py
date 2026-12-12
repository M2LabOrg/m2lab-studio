"""Layout-aware PDF reading: columns, boxes, captions, tables, equations and readable labels.

``data/two-column-article.pdf`` is built from ``two-column-article.tex`` with pdflatex (Computer Modern fonts,
two columns, a framed box with a display equation). Its text is written for these tests and is CC0.
"""

from pathlib import Path

import pytest

from m2lab.extract import evidence_label, extract_file
from m2lab.extract.pdf_layout import clean_text, equation_text, join_lines, read_layout

pytest.importorskip("pdfplumber")
ARTICLE = Path(__file__).parent / "data" / "two-column-article.pdf"


@pytest.fixture(scope="module")
def layout():
    return read_layout(ARTICLE)


def _block(layout, role, starts):
    return next(b for b in layout["blocks"] if b.role == role and b.text.startswith(starts))


def test_columns_are_read_in_order(layout):
    text = "\n".join(b.text for b in layout["blocks"])
    intro = _block(layout, "paragraph", "In the winter of 1986–7")
    # the whole first-column paragraph, not interleaved with the right column
    assert "the breeding population of common guillemots at a well-known colony fell by roughly eighty per cent" in intro.text
    assert text.index("1986–7") < text.index("Data and methods") < text.index("Pressure indices") < text.index("Results")


def test_headings_outline_and_labels(layout):
    titles = [h["title"] for h in layout["outline"]]
    assert ["Abstract", "1 Introduction", "2 Data and methods", "2.1 Pressure indices", "3 Results", "4 Discussion"] == \
        [t for t in titles if t[0].isdigit() or t == "Abstract"]
    para = _block(layout, "paragraph", "The composite of sea-level pressure")
    assert para.label == "Page 1 · Results"
    assert _block(layout, "title", "Cold winters").label == "Page 1 · Title"


def test_box_equation_is_rebuilt(layout):
    eq = next(b for b in layout["blocks"] if b.role == "equation" and "ln N" in b.text)
    assert eq.text.startswith("ln N_{t+1} = ln N_t + r − \\frac{σ_d^2}{2} + ∑_{i=1}^2 β_i X_{i,t} + ε_t")
    assert eq.label == "Page 1 · Box 1 · Equation 1"
    assert _block(layout, "caption", "Box 1").text == "Box 1: Population model"
    aic = next(b for b in layout["blocks"] if b.role == "equation" and b.text.startswith("AIC"))
    assert aic.text.startswith("AIC = 2k − 2 ln \\hat{L}") and aic.label == "Page 1 · Equation 2"
    # inline maths stays inside its sentence, with readable subscripts
    where = _block(layout, "paragraph", "where r is the intrinsic growth rate")
    assert "σ_d^2 is the demographic variance, X_{i,t} are the climate covariates and ε_t ∼ N(0,σ_e^2)." in where.text


def test_table_and_captions(layout):
    table = next(b for b in layout["blocks"] if b.role == "table")
    assert table.rows[0] == ["Covariate", "Estimate", "SE", "p"]
    assert table.rows[2] == ["IDX2", "−0.31", "0.09", "0.002"]
    assert table.label == "Page 1 · Table 1"
    fig = _block(layout, "caption", "Figure 1:")
    assert fig.label == "Page 1 · Figure 1 caption" and fig.text.endswith("significant at the 5% level.")


def test_page_numbers_are_dropped(layout):
    assert not any(b.text.strip() == "1" for b in layout["blocks"])


def test_extract_file_gives_labelled_boxed_evidence(tmp_path):
    r = extract_file(ARTICLE, "F1", tmp_path, render_previews=False)
    texts = [e for e in r["evidence"] if e["kind"] == "text"]
    eq = next(e for e in texts if e.get("role") == "equation" and "ln N" in e["text"])
    assert eq["label"] == "Page 1 · Box 1 · Equation 1" and eq["page"] == 1
    assert 0 < eq["box"]["x"] < 0.5 and 0 < eq["box"]["w"] < 0.5  # inside the left column
    assert eq["text"].startswith("[equation (1)] ln N_{t+1}")
    assert any(t["name"] == "Table 1" and t["columns"][0] == "Covariate" for t in r["tables"])
    assert all(e.get("label") for e in r["evidence"])
    assert "page 1: 1 Introduction" in r["metadata"]["outline"]
    # no internal IDs in what people read
    assert not any(e["label"].startswith("F1") for e in r["evidence"])


def test_clean_text_and_join_lines():
    assert clean_text("eﬃcient ﬁtness na¨ıve") == "efficient fitness naïve"
    assert join_lines(["the popula-", "tion grew", "steadily."]) == "the population grew steadily."
    assert join_lines(["1986–", "7"]) == "1986– 7"  # an en dash is not a hyphenated word


def _c(text, x0, x1, top, size=10.0, bl=None, font="CMMI10"):
    return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": top + size, "size": size,
            "fontname": font, "bl": bl if bl is not None else top + size * 0.8}


def test_equation_text_subscripts_and_fractions():
    chars = [_c("x", 0, 5, 0), _c("i", 5.5, 8, 4, 7, bl=10.5), _c("=", 10, 16, 0, font="CMR10"),
             _c("a", 18, 23, -6, 7, bl=1.5), _c("b", 18, 23, 7, 7, bl=14)]
    rule = [{"x0": 17.5, "x1": 23.5, "top": 4.6, "bottom": 5.0}]
    assert equation_text(chars, rule) == "x_i = \\frac{a}{b}"


def test_labels_for_other_kinds():
    assert evidence_label({"kind": "title_block", "text": "material: AISI 304  (MATERIAL AISI 304)", "loc": "page 1"}) == \
        "Page 1 · Title block: material"
    assert evidence_label({"kind": "text", "text": "x", "loc": "sheet Costs, row 4"}) == "Sheet Costs · Row 4"
    assert evidence_label({"kind": "note", "text": "3. Break all edges", "loc": "page 2"}) == "Page 2 · Note 3"


def test_prose_never_names_files_by_id():
    from m2lab.agent import humanize_ids

    one = {"F1": {"name": "Significance_-_2016_-_Cold_case.pdf", "metadata": {}}}
    assert humanize_ids("F1 is a 6-page article. The box in F1 is garbled (F1:T27).", one) == \
        "This file is a 6-page article. The box in this file is garbled (F1:T27)."
    two = {"F1": {"name": "a.pdf", "metadata": {"Title": "Cold case"}}, "F2": {"name": "bracket_rev-B.pdf", "metadata": {}}}
    assert humanize_ids("F2 differs from F1.", two) == "bracket rev-B differs from “Cold case”."
