"""The reviewer accuracy benchmark: scoring, the rules-only baseline, and the two bugs it found."""
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[2] / "benchmark" / "reviewer"
sys.path.insert(0, str(BENCH))
import cases  # noqa: E402
import run  # noqa: E402

pytest.importorskip("reportlab")


def test_scoring_counts_found_missed_and_false_alarms():
    case = {"id": "c", "expected": [{"id": "rev", "kind": "rule", "match": [r"\brev", r"\bB\b", r"\bC\b"]},
                                    {"id": "mat", "kind": "judgement", "match": ["S235", "S355"]}]}
    findings = [
        {"severity": "critical", "title": "Title block says revision B but the table goes up to C"},
        {"severity": "major", "title": "Revision B is out of date; latest is C"},  # a repeat, not a false alarm
        {"severity": "minor", "title": "Scale missing"},  # a false alarm
        {"severity": "info", "title": "Fits without ISO 286"},  # info is never counted
    ]
    row = run.score_case(case, findings)
    assert row["found"] == ["rev"] and row["missed"] == ["mat"] and row["false_alarms"] == ["Scale missing"]
    s = run.summarise([row], [case])
    assert s["recall"] == 0.5 and s["by_kind"]["judgement"] == {"found": 0, "planted": 1}
    table = run.markdown([{**s, "model": "x", "cost_usd": 0.82, "seconds": 5015, "date": "d"},
                          {**s, "model": "y", "cost_usd": 0, "seconds": 25, "date": "d"}])
    assert "| x | 1 of 2 |" in table and "| $0.82 | 84 min | 0 of 0 | d |" in table and "| 25 s |" in table


def test_every_case_builds_and_ids_are_unique(tmp_path):
    built = cases.build(tmp_path)
    assert len({c["id"] for c, _ in built}) == len(cases.CASES)
    assert all(any(f.iterdir()) for _, f in built)
    assert {e["kind"] for c in cases.CASES for e in c["expected"]} == {"rule", "judgement"}


def test_rules_baseline_is_clean_on_clean_cases_and_finds_rule_mistakes(tmp_path, monkeypatch):
    for k in ("OPENROUTER_API_KEY", "M2LAB_POLICY", "M2LAB_MODEL"):
        monkeypatch.delenv(k, raising=False)
    for k in ("M2LAB_INBOX", "M2LAB_OUTBOX", "M2LAB_GRAPH_DB", "INDEXER_DB", "M2LAB_HITL", "M2LAB_LLM_PROVIDER"):
        monkeypatch.setenv(k, "")  # run_model sets them; monkeypatch puts them back afterwards
    r = run.run_model(None, ["pump-clean", "pump-quantity", "bracket-clean"], keep=tmp_path)
    assert r["false_alarms"] == 0
    assert r["found"] == 1 and r["cost_usd"] == 0
    assert r["parallel"] == 3 and len(r["cases"]) == 3  # the cases ran side by side, in their own processes
    assert sorted(c["case"] for c in r["cases"]) == ["bracket-clean", "pump-clean", "pump-quantity"]


def test_spreadsheet_bom_ending_in_qty_is_read_once(tmp_path):
    from m2lab.extract import extract_file

    p = tmp_path / "bom.xlsx"
    cases.bom_xlsx(p, cases.PUMP_BOM)
    fx = extract_file(p, "F1", tmp_path / "out")
    assert [r["part_number"] for r in fx["bom"]] == [r[1] for r in cases.PUMP_BOM]


def test_general_tolerance_in_the_notes_is_not_reported_missing(tmp_path):
    from m2lab import rules
    from m2lab.extract import extract_file

    p = tmp_path / "bracket.pdf"
    cases.bracket_pdf(p, cases.BRACKET)
    fx = extract_file(p, "F1", tmp_path / "out")
    assert not any("general_tolerance" in f["title"] or "tolerance" in f["title"].lower()
                   for f in rules.drawing_findings(fx))
