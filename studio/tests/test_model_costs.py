import json

from m2lab import model_costs as mc


def test_every_pair_is_priced():
    for thinking, eyes in mc.PAIRS.values():
        assert thinking in mc.PRICES and eyes in mc.PRICES


def test_proposed_pair_is_cheaper_than_today():
    today = mc.pair_cost(mc.PAIRS["Today's default"], mc.TYPICAL)
    proposed = mc.pair_cost(mc.PAIRS["Proposed: DeepSeek pair"], mc.TYPICAL)
    assert proposed < today / 3


def test_usage_from_audit_averages_per_job(tmp_path):
    log = tmp_path / "llm-audit.jsonl"
    lines = [
        {"job": "a", "input_tokens": 1000, "output_tokens": 100},
        {"job": "a", "purpose": "eyes-describe", "input_tokens": 500, "output_tokens": 50},
        {"job": "b", "input_tokens": 3000, "output_tokens": 300},
        {"job": "b", "blocked": True, "reason": "cap"},
    ]
    log.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    usage, n = mc.usage_from_audit(log)
    assert n == 2
    assert usage["thinking"] == (2000, 200) and usage["eyes"] == (250, 25)


def test_main_without_audit_uses_typical(tmp_path, capsys):
    assert mc.main([str(tmp_path / "missing.jsonl")]) == 0
    assert "typical file" in capsys.readouterr().out
