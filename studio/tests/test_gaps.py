"""Remarks that something is missing are shown together; nothing else is, and nothing is lost."""

from __future__ import annotations

import pytest

from m2lab.gaps import in_group, is_gap, together


def f(i, title, **k):
    x = {"id": i, "severity": "major", "origin": "agent", "category": "other", "title": title, "detail": "", "evidence": [], **k}
    return {**x, "gap": is_gap(x)}


@pytest.mark.parametrize("title", [
    "Plate height is not dimensioned anywhere on the drawing",
    "Drawing parts list omits material for 4 of 5 items",
    "Specification TS-2000 has no revision, date or owner",
    "AC-1042 galvanising per ISO 1461 not specified on drawing or BOM",
    "Invoice without a due date",
])
def test_something_missing(title):
    assert is_gap({"title": title})


@pytest.mark.parametrize("title", [
    # found by the run of 2 January 2027: each of these needs its own place in the list
    "Drive shaft AC-1050: specification demands 42CrMo4, purchasing BOM buys C45",
    "Bearing part number conflict: drawing/BOM SKF-6204-2RS vs spec SKF-6205-2RS",
    "Ø25 H7/g6 shaft fit matches 6205 bore, not the 6204 listed",
    "Hot dip galvanising after machining will close the Ø40 H7 bore",
    "SKF-6205-2RS is on the drawing but not in the purchasing BOM",
    "Wall thickness is not sufficient for the stated pressure",
    "Drawing revision no longer matches the order",
    "Total does not match the sum of the lines, VAT line missing",
])
def test_contradictions_and_judgements_stand_alone(title):
    assert not is_gap({"title": title})


def test_safety_critical_rule_and_edited_findings_stand_alone():
    t = "No guard shown"
    assert in_group(f("A", t))
    for k in ({"category": "safety"}, {"category": "security"}, {"severity": "critical"}, {"origin": "rules"},
              {"severity": "minor"}, {"user_edit": {"title": "x"}}):
        assert not in_group(f("A", t, **k)), k
    assert not in_group({"title": t, "severity": "major", "origin": "agent"})  # results from before this rule


def test_order_and_every_finding_are_kept():
    fs = [f("1", "The bore closes up"), f("2", "No material"), f("3", "Shaft is the wrong steel"), f("4", "No revision")]
    assert [[x["id"] for x in row] for row in together(fs)] == [["1"], ["2", "4"], ["3"]]
    assert together(fs[:3]) == [[x] for x in fs[:3]]  # one alone is not a group
    assert together([]) == []


def test_the_report_has_one_heading_and_all_the_details(tmp_path):
    from m2lab.outputs import write_report

    fs = [f("1", "No material", detail="Wrong steel could be bought."), f("2", "Shaft is the wrong steel"),
          f("3", "No revision", review={"verdict": "dismiss", "reason": "Draft"}), f("4", "No scale", severity="minor")]
    text = write_report({"name": "j", "files": [], "findings": fs}, tmp_path / "r.md")
    heads = [line.split(" ", 2)[0] + " " + line.split(" ", 2)[2] for line in text.splitlines() if line.startswith("###")]
    assert heads == ["### Missing details (2)", "#### No material", "#### No revision", "### Shaft is the wrong steel", "### No scale"]
    assert "Wrong steel could be bought." in text and "dismissed — Draft" in text
    assert text.index("Shaft is") < text.index("## Also noticed") < text.index("No scale")
