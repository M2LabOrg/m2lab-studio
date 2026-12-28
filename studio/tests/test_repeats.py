"""Repeated findings are not recorded twice, and smaller points are folded under "Also noticed"."""

from __future__ import annotations

import pytest

from m2lab.agent import JobContext, build_tools
from m2lab.repeats import is_aside, same_problem


def f(title, *evidence, **k):
    return {"title": title, "evidence": list(evidence) or ["F1:N3"], **k}


@pytest.mark.parametrize("a, b", [
    # real pairs from the benchmark runs of 18 December 2026
    ("Hot-dip galvanising after machining conflicts with the Ø40 H7 bore and Ra 1.6 finish",
     "Hot dip galvanising after machining conflicts with Ø40 H7 bore and Ra 1.6"),
    ("M8 thread callout lacks pitch and blind-hole depth", "M8 thread callout incomplete (no tolerance class or depth)"),
])
def test_the_same_problem_in_other_words(a, b):
    assert same_problem(f(a), f(b)) and same_problem(f(b), f(a))


@pytest.mark.parametrize("a, b", [
    ("Quantity mismatch for AC-1050: drawing 1, BOM 2", "Quantity mismatch for AC-1042: drawing 1, BOM 2"),
    ("Title block says revision B", "Title block says revision C"),
    ("Surface finish missing for bore Ø40", "Tolerance missing for bore Ø40"),
    ("Hole position has no tolerance", "Hole diameter has no tolerance"),
    ("AC-1050 heat treatment missing from the purchasing BOM", "AC-1042 galvanising missing from the purchasing BOM"),
    ("Drawing has no scale", "Drawing has no date"),
])
def test_different_problems_stay_apart_even_at_the_same_place(a, b):
    assert not same_problem(f(a), f(b)) and not same_problem(f(b), f(a))


def test_similar_titles_about_different_files_stay_apart():
    a = "General tolerance note absent beside the bearing housing"
    assert not same_problem(f(a, "F1:N3"), f(a + " bore", "F2:N3"))


def _record(ctx):
    tool = next(t for t in build_tools(ctx) if t.name == "record_finding")
    return lambda sev, title, **k: tool.invoke({"severity": sev, "category": "other", "title": title, "detail": k.pop("detail", "x"),
                                               "evidence_ids": ["F1:N3"], **k})


@pytest.fixture()
def ctx():
    rule = {"id": "F1:F1", "severity": "minor", "category": "other", "title": "Title block does not state material grade",
            "detail": "Usually present.", "evidence": ["F1:N3"], "recommendation": "", "origin": "rules"}
    return JobContext("j", [{"file_id": "F1", "name": "a.pdf", "evidence": [{"id": "F1:N3", "text": "t"}]}], [rule])


def test_a_repeat_is_refused_with_a_way_through(ctx):
    record = _record(ctx)
    assert record("major", "Galvanising after machining closes the H7 bore") == "Recorded finding A1."
    said = record("minor", "Galvanising after machining will close up the H7 bore")
    assert said.startswith("Not added: already recorded as A1") and len(ctx.findings) == 2
    assert ctx.findings[1]["severity"] == "major"
    # the agent insists that it is another problem: that is its call
    assert record("minor", "Galvanising after machining will close up the H7 bore thread", different_from="A1") == "Recorded finding A2."


def test_a_repeat_of_a_rule_finding_can_raise_it_but_never_lower_it(ctx):
    record = _record(ctx)
    assert "higher severity" in record("critical", "Material grade not stated in the title block", detail="Wrong steel could be bought.")
    assert len(ctx.findings) == 1
    x = ctx.findings[0]
    assert x["severity"] == "critical" and "Usually present." in x["detail"] and "Wrong steel" in x["detail"]
    record("info", "Material grade not stated in the title block")
    assert x["severity"] == "critical"


def test_smaller_points_are_asides():
    assert is_aside({"severity": "minor", "origin": "agent"}) and is_aside({"severity": "info", "origin": "rules"})
    assert not is_aside({"severity": "minor", "origin": "rules"}) and not is_aside({"severity": "major", "origin": "agent"})


def test_the_report_puts_smaller_points_last(tmp_path):
    from m2lab.outputs import write_report

    def finding(i, sev, title):
        return {"id": i, "severity": sev, "category": "other", "title": title, "detail": "", "evidence": [], "origin": "agent"}

    job = {"name": "j", "files": [], "findings": [finding("A1", "minor", "Small"), finding("A2", "major", "Big")]}
    text = write_report(job, tmp_path / "r.md")
    assert text.index("Big") < text.index("## Also noticed") < text.index("Small")
    job["findings"] = [finding("A1", "minor", "Small")]  # nothing bigger: no need to fold anything
    assert "Also noticed" not in write_report(job, tmp_path / "r.md")
