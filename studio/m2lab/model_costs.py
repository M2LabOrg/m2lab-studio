"""Estimate what one file costs with different model pairs (a thinking model plus an eyes model).

Proposal only: nothing here changes the default model. Run ``python -m m2lab.model_costs`` on a
computer where Studio has processed some files and it prices *your* average file from the local
audit log (token counts only, never content). With no audit log it uses a typical file instead.

Prices are USD per million tokens from OpenRouter's model pages (header price, checked 18 Dec 2026).
They change often and zero-data-retention providers can cost more, so treat the result as a guide.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

# (input, output) USD per 1M tokens
PRICES = {
    "anthropic/claude-sonnet-4.5": (3.00, 15.00),
    "anthropic/claude-sonnet-5.5": (2.00, 10.00),
    "google/gemini-3.8-flash": (0.75, 3.75),
    "deepseek/deepseek-v4-pro": (0.90, 1.50),
    "deepseek/deepseek-v4.1-flash": (0.30, 1.20),
    "deepseek/deepseek-v4.1-flash-1214": (0.034, 0.46),
}

# name -> (thinking model, eyes model)
PAIRS = {
    "Today's default": ("anthropic/claude-sonnet-4.5", "anthropic/claude-sonnet-4.5"),
    "Proposed: DeepSeek pair": ("deepseek/deepseek-v4-pro", "deepseek/deepseek-v4.1-flash-1214"),
    "Mixed: DeepSeek thinks, Gemini looks": ("deepseek/deepseek-v4-pro", "google/gemini-3.8-flash"),
    "Premium: Claude thinks, Gemini looks": ("anthropic/claude-sonnet-5.5", "google/gemini-3.8-flash"),
}

# A typical drawing or BOM file when there is no audit log yet: the agent run (planner plus the
# reviewer and cross-checker subagents) and four page pictures for the eyes (max_tokens=900 each).
TYPICAL = {"thinking": (60_000, 6_000), "eyes": (8_000, 3_600)}


def cost(model: str, tokens_in: int, tokens_out: int) -> float:
    pin, pout = PRICES[model]
    return (tokens_in * pin + tokens_out * pout) / 1_000_000


def pair_cost(pair: tuple[str, str], usage: dict) -> float:
    thinking, eyes = pair
    return cost(thinking, *usage["thinking"]) + cost(eyes, *usage["eyes"])


def usage_from_audit(path: Path) -> tuple[dict, int] | None:
    """Average tokens per job from the audit log, split into thinking and eyes calls."""
    if not path.exists():
        return None
    per_job: dict[str, dict] = defaultdict(lambda: {"thinking": [0, 0], "eyes": [0, 0]})
    for line in path.read_text().splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        job = e.get("job")
        if not job or e.get("blocked") or e.get("input_tokens") is None:
            continue
        kind = "eyes" if str(e.get("purpose", "")).startswith("eyes") else "thinking"
        per_job[job][kind][0] += int(e.get("input_tokens") or 0)
        per_job[job][kind][1] += int(e.get("output_tokens") or 0)
    if not per_job:
        return None
    n = len(per_job)
    avg = {k: tuple(round(sum(j[k][i] for j in per_job.values()) / n) for i in (0, 1)) for k in ("thinking", "eyes")}
    return avg, n


def report(usage: dict, source: str) -> str:
    rows = [f"Tokens per file ({source}): thinking {usage['thinking'][0]:,} in / {usage['thinking'][1]:,} out, "
            f"eyes {usage['eyes'][0]:,} in / {usage['eyes'][1]:,} out", ""]
    for name, pair in PAIRS.items():
        c = pair_cost(pair, usage)
        rows.append(f"{name:40s} ${c:.3f} per file   ${c * 100:.2f} per 100 files   ({pair[0]} + {pair[1]})")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        path = Path(argv[0])
    else:
        from .policy import audit_path
        path = audit_path()
    found = usage_from_audit(path)
    if found:
        usage, n = found
        print(report(usage, f"average of {n} files in your audit log"))
    else:
        print(report(TYPICAL, "a typical file; no audit log found yet"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
