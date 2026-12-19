"""One small, budgeted benchmark session: PDF speed, and single agent vs swarm vs parallel subagents.

    OPENROUTER_API_KEY=sk-or-... python benchmark/budget_session.py --budget-usd 2.00

Steps, in order of value (each one is skipped if it could take the session past the budget):
  0. Free: time the reading stages on the 5, 30 and 100 page test PDFs.
  1. Flash, single agent, one job per PDF (short, medium, long).
  2. Flash on 3 reviewer benchmark cases (a clean bracket, a judgement case, a 3-file pump package),
     once each with the single agent, parallel subagents and the swarm.
  3. Flash on the medium PDF with parallel subagents and with the swarm.
  4. Optional: V4 Pro, single agent, on the medium PDF.

Every job runs under a per-job token and call cap written into its policy, so its worst case is known before it
starts. The real cost of each step (OpenRouter's own per-call figure) is added to a spend file; the next step only
starts if spent + its worst case stays within ``--budget-usd``. Nothing is retried.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "pdf_speed"))
FLASH = "deepseek/deepseek-v4.1-flash"
PRO = "deepseek/deepseek-v4-pro"
CASES = ["bracket-clean", "bracket-material", "pump-bearing-vs-spec"]
# per-job caps for the reviewer cases (small packages: past runs used 1 to 15 calls)
CASE_LIMITS = {"max_input_tokens_per_job": 150_000, "max_calls_per_job": 30, "max_output_tokens_per_call": 4096}


def main(argv=None) -> int:
    from run import load_spend, save_spend, worst_case  # benchmark/pdf_speed/run.py

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--budget-usd", type=float, default=2.0)
    ap.add_argument("--spend-file", default=str(HERE / "results" / f"{time.strftime('%Y-%m-%d')}_budget-session-spend.json"))
    ap.add_argument("--skip-pro", action="store_true")
    ap.add_argument("--skip-free", action="store_true")
    ap.add_argument("--pdf-max-input-tokens", type=int, default=300_000, help="Per-job input token cap for the PDFs")
    ap.add_argument("--case-max-input-tokens", type=int, default=CASE_LIMITS["max_input_tokens_per_job"])
    ap.add_argument("--max-calls", type=int, default=40, help="Per-job model call cap")
    ap.add_argument("--max-output-tokens", type=int, default=4096, help="Per-call output token cap")
    ap.add_argument("--swarm-pdf-modes", default="parallel,swarm", help="Modes to run on the medium PDF in step 3")
    args = ap.parse_args(argv)
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Set OPENROUTER_API_KEY first.")
    spend_file = Path(args.spend_file)
    spend_file.parent.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    pdf_run = [py, str(HERE / "pdf_speed" / "run.py"), "--budget-usd", str(args.budget_usd), "--spend-file", str(spend_file),
               "--max-input-tokens", str(args.pdf_max_input_tokens), "--max-calls", str(args.max_calls),
               "--max-output-tokens", str(args.max_output_tokens)]
    CASE_LIMITS.update({"max_input_tokens_per_job": args.case_max_input_tokens, "max_calls_per_job": args.max_calls,
                        "max_output_tokens_per_call": args.max_output_tokens})

    def sh(cmd, env=None):
        print("\n$ " + " ".join(c for c in cmd if not c.startswith("sk-")), flush=True)
        subprocess.run(cmd, check=False, env={**os.environ, **(env or {})})

    # 0. free
    if not args.skip_free:
        sh([py, str(HERE / "pdf_speed" / "run.py")])
    # 1. Flash on the three PDFs
    sh(pdf_run + ["--model", FLASH])
    # 2. three reviewer cases, three ways
    import yaml

    pol_file = Path(tempfile.mkdtemp(prefix="m2lab-bench-policy-")) / "policy.yaml"
    pol_file.write_text(yaml.safe_dump({"limits": CASE_LIMITS}))
    per_run = len(CASES) * worst_case(FLASH, CASE_LIMITS["max_input_tokens_per_job"], CASE_LIMITS["max_calls_per_job"],
                                      CASE_LIMITS["max_output_tokens_per_call"])
    for mode in ("single", "parallel", "swarm"):
        spend = load_spend(spend_file)
        if spend["spent_usd"] + per_run > args.budget_usd:
            print(f"STOP before reviewer cases ({mode}): could cost up to ${per_run:.2f}, spent ${spend['spent_usd']:.2f}.")
            break
        out = Path(tempfile.mkdtemp(prefix="m2lab-bench-out-"))
        cmd = [py, str(HERE / "reviewer" / "run.py"), "--model", FLASH, "--mode", mode, "--out", str(out)]
        for c in CASES:
            cmd += ["--case", c]
        sh(cmd, env={"M2LAB_POLICY": str(pol_file)})
        for f in out.glob("*.json"):
            r = json.loads(f.read_text())
            dest = HERE / "results" / f"{f.stem}_3cases.json"
            dest.write_text(json.dumps(r, indent=2))
            spend["spent_usd"] = round(spend["spent_usd"] + r["cost_usd"], 4)
            spend["runs"].append({"reviewer_cases": CASES, "model": FLASH, "agent_mode": mode,
                                  "cost_usd": r["cost_usd"], "seconds": r["seconds"]})
        save_spend(spend_file, spend)
    # 3. the medium PDF with the other two ways
    for mode in [m for m in args.swarm_pdf_modes.split(",") if m]:
        sh(pdf_run + ["--model", FLASH, "--mode", mode, "--pdf", "medium"])
    # 4. optional Pro run
    if not args.skip_pro:
        sh(pdf_run + ["--model", PRO, "--pdf", "medium"])
    spend = load_spend(spend_file)
    print(f"\nSession spend: ${spend['spent_usd']:.2f} of ${args.budget_usd:.2f}. Spend file: {spend_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
