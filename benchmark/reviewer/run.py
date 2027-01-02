"""Run the reviewer accuracy benchmark and score found, missed and false alarms.

    # Rules only, no AI and no cost (the baseline):
    python benchmark/reviewer/run.py

    # A model through OpenRouter (your key, your policy; from a few cents to about a dollar, see the README):
    OPENROUTER_API_KEY=sk-or-... python benchmark/reviewer/run.py --model deepseek/deepseek-v4-pro

    # Several models, and a markdown table for the README:
    python benchmark/reviewer/run.py --model deepseek/deepseek-v4-pro --model anthropic/claude-sonnet-5.5 --markdown

Each case runs as one Studio job in a throw-away inbox and outbox, through the same pipeline and policy
gateway as the app (redaction, ZDR routing, budgets). Findings marked "info" are not counted.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COUNTED = {"critical", "major", "minor"}


def finding_text(f: dict) -> str:
    return " ".join(str(f.get(k) or "") for k in ("title", "detail", "recommendation"))


def matches(expected: dict, finding: dict) -> bool:
    text = finding_text(finding)
    return all(re.search(p, text, re.IGNORECASE) for p in expected["match"])


def score_case(case: dict, findings: list[dict]) -> dict:
    """Greedy one-to-one matching of planted mistakes to findings."""
    counted = [f for f in findings if f.get("severity") in COUNTED]
    used: set[int] = set()
    found, missed = [], []
    for exp in case["expected"]:
        hit = next((i for i, f in enumerate(counted) if i not in used and matches(exp, f)), None)
        if hit is None:
            missed.append(exp["id"])
        else:
            used.add(hit)
            found.append(exp["id"])
    # A second finding about the same planted mistake is a repeat, not a false alarm
    repeats = {i for i, f in enumerate(counted) if i not in used and any(matches(e, f) for e in case["expected"])}
    false_alarms = [counted[i]["title"] for i in range(len(counted)) if i not in used and i not in repeats]
    return {"case": case["id"], "found": found, "missed": missed, "false_alarms": false_alarms}


def judged(case: dict, findings: list[dict]) -> list[dict]:
    """Every finding with its severity and where Studio shows it, so a later change can be compared with this run."""
    from m2lab.gaps import is_gap
    from m2lab.repeats import is_aside

    return [{"severity": f.get("severity"), "title": f.get("title"), "detail": f.get("detail"), "origin": f.get("origin"),
             "category": f.get("category"), "gap": is_gap(f), "also_noticed": is_aside(f),
             "planted": [e["id"] for e in case["expected"] if matches(e, f)]} for f in findings]


def rows_to_read(rows: list[dict]) -> int:
    """How many lines the false alarms take in the main list, where "Missing details" counts as one."""
    from m2lab.gaps import together

    return sum(len(together([f for f in r.get("findings", [])
                             if f["severity"] in COUNTED and not f["also_noticed"] and not f["planted"]])) for r in rows)


def folded(rows: list[dict]) -> int:
    """How many of the false alarms sit under "Also noticed" instead of with the main issues."""
    return sum(1 for r in rows for f in r.get("findings", [])
               if f["severity"] in COUNTED and f["also_noticed"] and not f["planted"])


def summarise(rows: list[dict], cases: list[dict]) -> dict:
    kinds = {e["id"]: e["kind"] for c in cases for e in c["expected"]}
    planted = sum(len(c["expected"]) for c in cases)
    found = [x for r in rows for x in r["found"]]
    fa = sum(len(r["false_alarms"]) for r in rows)
    by_kind = {}
    for k in ("rule", "judgement"):
        total = sum(1 for v in kinds.values() if v == k)
        by_kind[k] = {"found": sum(1 for x in found if kinds[x] == k), "planted": total}
    return {"planted": planted, "found": len(found), "missed": planted - len(found), "false_alarms": fa,
            "recall": round(len(found) / planted, 3) if planted else None,
            "precision": round(len(found) / (len(found) + fa), 3) if (found or fa) else None, "by_kind": by_kind}


def _run_case(model: str | None, case_id: str, folder: str, cw: str, policy: str | None,
              mode: str = "single") -> tuple[dict, float]:
    """Run one case as one Studio job. Runs in its own process, because Studio reads its paths from env vars."""
    import shutil

    import cases as bench

    case = next(c for c in bench.CASES if c["id"] == case_id)

    if model:
        os.environ.update({"M2LAB_LLM_PROVIDER": "openrouter", "M2LAB_MODEL": model, "M2LAB_AGENT_MODE": mode})
    else:
        os.environ["M2LAB_LLM_PROVIDER"] = "none"

    from m2lab.cli import _pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    # Each case gets its own inbox, outbox and knowledge graph, so cases can't help or confuse each other
    cw = Path(cw)
    inbox, outbox = cw / "inbox", cw / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    os.environ.update({"M2LAB_INBOX": str(inbox), "M2LAB_OUTBOX": str(outbox), "M2LAB_GRAPH_DB": str(cw / "graph.db"),
                       "INDEXER_DB": str(cw / "kb" / "indexer.db"), "M2LAB_HITL": "off",
                       "M2LAB_POLICY": policy or str(cw / "policy.yaml")})
    s = load_settings()
    worker = Inbox(s, lambda: _pipeline(s), reprocess=True)
    dest = inbox / case["id"]
    shutil.copytree(folder, dest, dirs_exist_ok=True)
    t0 = time.time()
    jid = worker.submit(dest)
    while worker.work_once(timeout=0.1):
        pass
    result = outbox / jid / "result.json" if jid else None
    res = json.loads(result.read_text()) if result and result.exists() else {}
    findings = res.get("findings", [])
    job = (worker.ledger.get_job(jid) if jid else None) or {}
    row = score_case(case, findings)
    row["status"] = job.get("status")
    # "agent" means the model finished the review; "degraded" means it did not answer and the job fell back to rules
    row["mode"] = res.get("mode") or job.get("mode") or ""
    row["seconds"] = round(time.time() - t0)
    row["findings"] = judged(case, findings)
    cost = spent(s.state_dir / "llm-audit.jsonl")
    row["cost_usd"] = round(cost, 4)
    return row, cost


def spent(audit: Path) -> float:
    cost = 0.0
    if audit.exists():
        for line in audit.read_text().splitlines():
            try:
                cost += float(json.loads(line).get("cost_usd") or 0)
            except (ValueError, json.JSONDecodeError):
                pass
    return cost


def _stop_at(limit: float, runs: Path, pool, done) -> None:
    """Stop every case as soon as the calls so far cost more than ``limit``. Calls already on their way still count."""
    while not done.wait(1):
        cost = sum(spent(a) for a in runs.glob("*/outbox/.state/llm-audit.jsonl"))
        if cost > limit:
            print(f"  Stopped: ${cost:.2f} spent, over the limit of ${limit:.2f}. What was done is in {runs}", flush=True)
            for p in list((getattr(pool, "_processes", None) or {}).values()):
                p.terminate()
            return


def run_model(model: str | None, only: list[str] | None = None, keep: Path | None = None, jobs: int = 0,
              mode: str = "single", max_usd: float | None = None) -> dict:
    """Run every case for one model. Cases run side by side (``jobs`` at a time, default all of them):
    a model run is almost all waiting on the model, so this cuts the wall-clock time to about the slowest case."""
    import multiprocessing as mp
    import threading
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool

    import cases as bench

    work = Path(keep) if keep else Path(tempfile.mkdtemp(prefix="m2lab-bench-"))
    if model and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Set OPENROUTER_API_KEY to run a model (or leave out --model for the rules-only baseline).")
    policy = os.environ.get("M2LAB_POLICY")  # your own policy, if you have one; else the defaults

    built = bench.build(work / "cases", only)
    t0 = time.time()
    workers = max(1, min(jobs or len(built), len(built)))
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as pool:
        futs = [pool.submit(_run_case, model, case["id"], str(folder), str(work / "runs" / case["id"]), policy, mode)
                for case, folder in built]
        done = threading.Event()
        if max_usd is not None:
            threading.Thread(target=_stop_at, args=(max_usd, work / "runs", pool, done), daemon=True).start()
        rows, cost, unfinished = [], 0.0, []
        for (case, _), fut in zip(built, futs):
            try:
                row, c = fut.result()
            except BrokenProcessPool:
                unfinished.append(case["id"])
                continue
            rows.append(row)
            cost += c
            print(f"  {case['id']:<22} found {len(row['found'])}/{len(case['expected'])}"
                  f"  false alarms {len(row['false_alarms'])}  ({row['status']}, {row['mode'] or '-'}, {row['seconds']} s)", flush=True)
        done.set()
    if unfinished:
        print(f"  Not finished, and left out of the score: {', '.join(unfinished)}", flush=True)
        cost = sum(spent(a) for a in (work / "runs").glob("*/outbox/.state/llm-audit.jsonl"))
    summary = summarise(rows, [c for c, _ in built if c["id"] not in unfinished])
    label = model if not model or mode == "single" else f"{model} ({mode})"
    return {"model": label or "rules only (no AI)", "agent_mode": mode if model else None, "date": time.strftime("%Y-%m-%d"), "seconds": round(time.time() - t0),
            "case_seconds": sum(r["seconds"] for r in rows), "parallel": workers,
            "cost_usd": round(cost, 4), **summary, "false_alarms_folded": folded(rows), "false_alarm_rows": rows_to_read(rows),
            "unfinished": unfinished, "fell_back": sum(1 for r in rows if model and r.get("mode") != "agent"), "cases": rows}


def _duration(seconds: int) -> str:
    return f"{seconds} s" if seconds < 90 else f"{round(seconds / 60)} min"


def markdown(results: list[dict]) -> str:
    lines = ["| Reviewer | Found | Rule checks | Judgement | False alarms | Precision | Cost | Time | Fell back | Date |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        k = r["by_kind"]
        lines.append(f"| {r['model']} | {r['found']} of {r['planted']} | {k['rule']['found']}/{k['rule']['planted']} | "
                     f"{k['judgement']['found']}/{k['judgement']['planted']} | {r['false_alarms']} | "
                     f"{r['precision'] if r['precision'] is not None else '-'} | ${r['cost_usd']:.2f} | {_duration(r['seconds'])} | "
                     f"{r.get('fell_back', 0)} of {len(r.get('cases', []))} | {r['date']} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", action="append", help="OpenRouter model ID; repeat for several. Leave out for rules only.")
    ap.add_argument("--case", action="append", help="Run only this case id; repeat for several.")
    ap.add_argument("--out", default=str(HERE / "results"), help="Folder for the results JSON")
    ap.add_argument("--jobs", type=int, default=0, help="Cases to run at once (default: all of them; 1 runs them one by one)")
    ap.add_argument("--mode", choices=("single", "parallel", "swarm"), default="single",
                    help="How the agents split the review: one Deep Agent (default), its subagents all at once, or a swarm")
    ap.add_argument("--max-usd", type=float, help="Stop the run when its calls have cost more than this")
    ap.add_argument("--markdown", action="store_true", help="Print a markdown table for the README")
    args = ap.parse_args(argv)
    results = []
    for model in args.model or [None]:
        print(f"\n{model or 'Rules only (no AI)'}" + (f" ({args.mode})" if model and args.mode != "single" else ""))
        r = run_model(model, args.case, jobs=args.jobs, mode=args.mode, max_usd=args.max_usd)
        results.append(r)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9.-]+", "_", r["model"]).strip("_")
        (out / f"{r['date']}_{name}.json").write_text(json.dumps(r, indent=2))
        print(f"  => found {r['found']} of {r['planted']}, {r['false_alarms']} false alarm(s) ({r['false_alarms_folded']} of them folded away, the rest in {r['false_alarm_rows']} rows), ${r['cost_usd']:.2f}, {r['seconds']} s, "
              f"{r.get('fell_back', 0)} case(s) fell back to rules only")
    if args.markdown:
        print("\n" + markdown(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
