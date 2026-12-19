"""PDF speed benchmark: how long Studio takes to read and review a PDF, per page and in all, and what it costs.

    # Free: time the reading stages only (no model), on the three test PDFs (built if missing)
    python benchmark/pdf_speed/run.py

    # One model run per PDF through OpenRouter, with a hard spending stop for the whole session
    OPENROUTER_API_KEY=sk-or-... python benchmark/pdf_speed/run.py --model deepseek/deepseek-v4.1-flash \
        --budget-usd 2.00 --spend-file /tmp/bench-spend.json

    # The same, with the review split another way (see M2LAB_AGENT_MODE in m2lab/agent.py)
    ... --model deepseek/deepseek-v4.1-flash --mode swarm --pdf medium

Each PDF runs as one Studio job in a throw-away inbox and outbox, through the real pipeline and policy gateway.
Spending: before each job the worst case is worked out from the per-job token cap (``--max-input-tokens``,
written into a policy for the run) and the model's price; a job that could take the session past
``--budget-usd`` is not started. What each job really cost (OpenRouter's own figure per call) is added to the
spend file, so several runs share one budget.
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
SIZES = {"short": 5, "medium": 30, "long": 100}


def pdf_paths(folder: Path) -> dict[str, Path]:
    found = {k: folder / f"TS-4100_{k}_{n}p.pdf" for k, n in SIZES.items()}
    if not all(p.exists() for p in found.values()):
        sys.path.insert(0, str(HERE))
        import make_pdfs

        make_pdfs.main([str(folder)])
    return found


# ── free stages ─────────────────────────────────────────────────────────────
def time_reading(path: Path) -> dict:
    """Time the stages that need no model: text layer, layout reader, page pictures, the whole extraction, rules."""
    import pdfplumber
    from pypdf import PdfReader

    from m2lab import rules
    from m2lab.extract import extract_file
    from m2lab.extract.pdf_layout import read_layout

    out: dict = {"pdf": path.name}
    t = time.perf_counter()
    reader = PdfReader(str(path))
    per_page = []
    for page in reader.pages:
        t1 = time.perf_counter()
        page.extract_text(extraction_mode="layout")
        per_page.append(time.perf_counter() - t1)
    out["pages"] = len(reader.pages)
    out["text_layer_s"] = round(time.perf_counter() - t, 2)
    # the layout reader's per-page work (characters, ruling lines, tables), page by page
    with pdfplumber.open(str(path)) as pdf:
        for i, page in enumerate(pdf.pages):
            t1 = time.perf_counter()
            _ = page.chars, page.lines, page.rects
            page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"})
            per_page[i] += time.perf_counter() - t1
    t = time.perf_counter()
    layout = read_layout(path)
    out["layout_reader_s"] = round(time.perf_counter() - t, 2)
    out["blocks"] = len(layout["blocks"])
    out["equations"] = sum(1 for b in layout["blocks"] if getattr(b, "role", "") == "equation")
    with tempfile.TemporaryDirectory() as d:
        t = time.perf_counter()
        fx = extract_file(path, "F1", Path(d))
        out["extraction_s"] = round(time.perf_counter() - t, 2)  # all of it, page pictures included
        out["previews"] = len(fx["previews"])
        t = time.perf_counter()
        rules.guess_type(fx)
        out["rules_s"] = round(time.perf_counter() - t, 3)
    out["reading_s_per_page"] = round(out["extraction_s"] / out["pages"], 3)
    slow = max(range(len(per_page)), key=per_page.__getitem__)
    out["slowest_page"] = {"page": slow + 1, "seconds": round(per_page[slow], 3)}
    out["pages_per_minute_reading"] = round(out["pages"] / out["extraction_s"] * 60) if out["extraction_s"] else None
    return out


# ── spending guard ──────────────────────────────────────────────────────────
def price(model: str) -> tuple[float, float]:
    """USD per 1M tokens (input, output). From m2lab.model_costs, else OpenRouter's public model list."""
    from m2lab.model_costs import PRICES

    if model in PRICES:
        return PRICES[model]
    import urllib.request

    with urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=20) as r:
        for m in json.load(r)["data"]:
            if m["id"] == model:
                p = m["pricing"]
                return float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6
    raise SystemExit(f"No price known for {model}")


def worst_case(model: str, max_in: int, max_calls: int, max_out: int) -> float:
    pin, pout = price(model)
    return (max_in * pin + max_calls * max_out * pout) / 1e6


def load_spend(path: Path | None) -> dict:
    if path and path.exists():
        return json.loads(path.read_text())
    return {"spent_usd": 0.0, "runs": []}


def save_spend(path: Path | None, data: dict) -> None:
    if path:
        path.write_text(json.dumps(data, indent=2))


# ── one model job ───────────────────────────────────────────────────────────
def run_job(model: str, mode: str, pdf: Path, work: Path, limits: dict) -> dict:
    """One PDF as one Studio job, in its own process (Studio reads its paths from environment variables)."""
    import shutil

    import yaml

    from m2lab import policy as pol

    inbox, outbox = work / "inbox", work / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    base = pol.load_policy(Path(os.environ["M2LAB_POLICY"])) if os.environ.get("M2LAB_POLICY") else {}
    base.setdefault("limits", {}).update(limits)
    (work / "policy.yaml").write_text(yaml.safe_dump(base))
    os.environ.update({"M2LAB_LLM_PROVIDER": "openrouter", "M2LAB_MODEL": model, "M2LAB_AGENT_MODE": mode,
                       "M2LAB_INBOX": str(inbox), "M2LAB_OUTBOX": str(outbox), "M2LAB_GRAPH_DB": str(work / "graph.db"),
                       "INDEXER_DB": str(work / "kb" / "indexer.db"), "M2LAB_HITL": "off",
                       "M2LAB_POLICY": str(work / "policy.yaml")})
    from m2lab.cli import _pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    worker = Inbox(s, lambda: _pipeline(s), reprocess=True)
    dest = inbox / pdf.name
    shutil.copy(pdf, dest)
    t0 = time.time()
    jid = worker.submit(dest)
    while worker.work_once(timeout=0.1):
        pass
    seconds = time.time() - t0
    res_path = outbox / jid / "result.json" if jid else None
    res = json.loads(res_path.read_text()) if res_path and res_path.exists() else {}
    job = (worker.ledger.get_job(jid) if jid else None) or {}
    calls = []
    audit = s.state_dir / "llm-audit.jsonl"
    for line in (audit.read_text().splitlines() if audit.exists() else []):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not e.get("blocked") and e.get("input_tokens") is not None:
            calls.append(e)
    cost = sum(float(c.get("cost_usd") or 0) for c in calls)
    timed = [c for c in calls if c.get("seconds") is not None]
    pages = res.get("files", [{}])[0].get("page_count") if res.get("files") else None
    findings = [f for f in res.get("findings", []) if f.get("severity") in ("critical", "major", "minor")]
    return {"pdf": pdf.name, "pages": pages, "model": model, "agent_mode": mode, "status": job.get("status"),
            "mode": res.get("mode") or job.get("mode"), "seconds": round(seconds), "cost_usd": round(cost, 4),
            "calls": len(calls), "tokens_in": sum(int(c.get("input_tokens") or 0) for c in calls),
            "tokens_out": sum(int(c.get("output_tokens") or 0) for c in calls),
            "slowest_call_s": max((c["seconds"] for c in timed), default=None),
            "fallback_calls": sum(1 for c in calls if c.get("model") and c["model"] != model),
            "seconds_per_page": round(seconds / pages, 1) if pages else None,
            "pages_per_minute": round(pages / seconds * 60, 1) if pages and seconds else None,
            "cost_per_page_usd": round(cost / pages, 5) if pages else None,
            "findings": len(findings), "finding_titles": [f["title"] for f in findings][:40]}


def _job_in_process(*args) -> dict:
    return run_job(*args)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdfs", default=str(HERE / "pdfs"), help="Folder with the test PDFs (built if missing)")
    ap.add_argument("--pdf", action="append", choices=list(SIZES), help="Only this size; repeat for several")
    ap.add_argument("--model", help="OpenRouter model ID. Leave out to time the free reading stages only.")
    ap.add_argument("--mode", choices=("single", "parallel", "swarm"), default="single")
    ap.add_argument("--budget-usd", type=float, default=2.0, help="Hard stop for the whole session (with --spend-file)")
    ap.add_argument("--spend-file", help="JSON file that keeps the session's spend across runs")
    ap.add_argument("--max-input-tokens", type=int, default=300_000, help="Per-job input token cap (policy limit)")
    ap.add_argument("--max-calls", type=int, default=40, help="Per-job model call cap (policy limit)")
    ap.add_argument("--max-output-tokens", type=int, default=4096, help="Per-call output token cap (policy limit)")
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args(argv)
    pdfs = pdf_paths(Path(args.pdfs))
    chosen = args.pdf or list(SIZES)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d")

    if not args.model:
        rows = [time_reading(pdfs[k]) for k in chosen]
        for r in rows:
            print(f"{r['pdf']:<28} {r['pages']:>3} pages  reading {r['extraction_s']:>6.2f} s "
                  f"({r['reading_s_per_page']:.3f} s/page, {r['pages_per_minute_reading']} pages/min)  "
                  f"layout {r['layout_reader_s']:.2f} s  slowest page {r['slowest_page']['page']} "
                  f"({r['slowest_page']['seconds']:.3f} s)")
        (out / f"{stamp}_reading_only.json").write_text(json.dumps(rows, indent=2))
        return 0

    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Set OPENROUTER_API_KEY to run a model.")
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor

    spend_path = Path(args.spend_file) if args.spend_file else None
    max_out = args.max_output_tokens
    limits = {"max_input_tokens_per_job": args.max_input_tokens, "max_calls_per_job": args.max_calls,
              "max_output_tokens_per_call": max_out}
    cap = worst_case(args.model, args.max_input_tokens, args.max_calls, max_out)
    rows = []
    for k in chosen:
        spend = load_spend(spend_path)
        if spend["spent_usd"] + cap > args.budget_usd:
            print(f"STOP: {k} could cost up to ${cap:.2f}; spent ${spend['spent_usd']:.2f} of ${args.budget_usd:.2f}.")
            break
        work = Path(tempfile.mkdtemp(prefix="m2lab-pdf-"))
        with ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn")) as pool:
            row = pool.submit(_job_in_process, args.model, args.mode, pdfs[k], work, limits).result()
        rows.append(row)
        spend["spent_usd"] = round(spend["spent_usd"] + row["cost_usd"], 4)
        spend["runs"].append({k2: row[k2] for k2 in ("pdf", "model", "agent_mode", "cost_usd", "seconds")})
        save_spend(spend_path, spend)
        print(f"{row['pdf']:<28} {row['mode']:<9} {row['seconds']:>5} s  {row['pages_per_minute']} pages/min  "
              f"${row['cost_usd']:.4f} (${row['cost_per_page_usd']}/page)  {row['calls']} calls, slowest "
              f"{row['slowest_call_s']} s, fallback calls {row['fallback_calls']}, {row['findings']} findings  "
              f"[session spend ${spend['spent_usd']:.2f}]", flush=True)
    name = re.sub(r"[^A-Za-z0-9.-]+", "_", f"{args.model}_{args.mode}").strip("_")
    (out / f"{stamp}_{name}.json").write_text(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
