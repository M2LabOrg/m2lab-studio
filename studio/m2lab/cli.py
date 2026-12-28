"""``m2lab``: command line for M2Lab Studio's inbox agent.

    m2lab studio               open the web Studio (inbox agent runs inside it)
    m2lab demo                 copy sample files into the inbox and start watching
    m2lab watch                watch the inbox folder and process what lands in it
    m2lab run PATH [PATH ...]  process files or folders once and print a summary
    m2lab ask "question"       ask the knowledge graph + knowledge base
    m2lab forecast FILE        backtest, forecast and explain a CSV/Excel time series
    m2lab forecast --demo      the same on built-in sample planning data (no key needed)
    m2lab samples DIR          write the sample files to DIR (--receipt-photos: phone photos of receipts)
    m2lab mcp                  let Claude Desktop or another MCP app read your projects (read-only)
    m2lab doctor               check the setup (model, MCP servers, folders)
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from pathlib import Path

from .settings import PRODUCT_NAME, load_settings, scrub


class _ScrubFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(str(record.msg))
        return True


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format="%(asctime)s  %(message)s",
                        datefmt="%H:%M:%S")
    for h in logging.getLogger().handlers:
        h.addFilter(_ScrubFilter())
    for noisy in ("httpx", "httpcore", "watchdog", "mcp", "openai", "langchain"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _pipeline(settings):
    from .pipeline import Pipeline

    return Pipeline(settings)


def cmd_watch(args) -> int:
    from .watcher import Inbox

    s = load_settings(inbox=args.inbox, outbox=args.outbox)
    print(f"\n  {PRODUCT_NAME} inbox\n  Drop files or folders in: {s.inbox}\n  Results appear in:        {s.outbox}\n"
          f"  Model: {s.describe_model()}\n")
    inbox = Inbox(s, lambda: _pipeline(s), reprocess=args.reprocess)
    try:
        inbox.run_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


def cmd_demo(args) -> int:
    from .samples import generate

    s = load_settings(inbox=args.inbox, outbox=args.outbox)
    made = generate(s.inbox)
    print(f"Copied {len(made)} sample files into {s.inbox}")
    return cmd_watch(args)


def sqlite_warning() -> str:
    """What to do if this Python's SQLite can freeze Studio, or an empty string if it is fine.

    3.51.0 and 3.51.1 can deadlock when several threads use a database (fixed in 3.51.2).
    """
    import sqlite3

    if sqlite3.sqlite_version_info[:3] not in {(3, 51, 0), (3, 51, 1)}:
        return ""
    return (f"SQLite {sqlite3.sqlite_version} has a fault that can make Studio freeze. Stop Studio and start it with "
            "`make run-local`, which replaces it, or if you use Homebrew run `brew update && brew upgrade sqlite`.")


def cmd_studio(args) -> int:
    """Run the web app (the Studio at /studio) with the inbox worker."""
    import os
    import runpy
    import webbrowser

    from .settings import REPO_ROOT

    app_py = REPO_ROOT / "client" / "app.py"
    if not app_py.exists():
        print("The web app lives in the repository's client/ folder. Run this from a clone of the repository.")
        return 1
    if args.inbox:
        os.environ["M2LAB_INBOX"] = str(Path(args.inbox).expanduser().resolve())
    if args.outbox:
        os.environ["M2LAB_OUTBOX"] = str(Path(args.outbox).expanduser().resolve())
    os.environ.setdefault("HOST", "127.0.0.1")
    os.environ["PORT"] = str(args.port)
    url = f"http://localhost:{args.port}/studio"
    print(f"{PRODUCT_NAME}: {url}")
    if warning := sqlite_warning():
        print(f"  ! {warning}")
    if not args.no_browser:
        threading_timer = __import__("threading").Timer(1.5, lambda: webbrowser.open(url))
        threading_timer.daemon = True
        threading_timer.start()
    sys.path.insert(0, str(app_py.parent))
    os.chdir(app_py.parent.parent)
    runpy.run_path(str(app_py), run_name="__main__")
    return 0


def cmd_samples(args) -> int:
    from .samples import generate, write_receipt_photos

    if args.receipt_photos:  # raw phone photos, to try the Scan page with
        for p in write_receipt_photos(Path(args.target)):
            print(p)
        return 0
    for p in generate(Path(args.target)):
        print(p)
    return 0


def cmd_run(args) -> int:
    from .watcher import Inbox

    s = load_settings(inbox=args.inbox, outbox=args.outbox)
    if args.hitl:
        s.hitl = args.hitl
    inbox = Inbox(s, lambda: _pipeline(s), reprocess=True)
    job_ids = []
    for raw in args.paths:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            print(f"Not found: {raw}", file=sys.stderr)
            continue
        if not p.is_relative_to(s.inbox.resolve()):  # copy outside files into the inbox first
            dest = s.inbox / p.name
            if p.is_dir():
                shutil.copytree(p, dest, dirs_exist_ok=True, symlinks=False)
            else:
                shutil.copy2(p, dest)
            p = dest
        jid = inbox.submit(p)
        if jid:
            job_ids.append(jid)
    while inbox.work_once(timeout=0.1):
        pass
    for jid in job_ids:
        _print_job(inbox.ledger.get_job(jid), s)
        job = inbox.ledger.get_job(jid)
        while job and job["status"] == "needs_review" and sys.stdin.isatty() and not args.no_input:
            print("\n  Waiting for your review:", "; ".join(job["review"].get("reasons", [])))
            ans = input("  [a]pprove / [r]eject? ").strip().lower()
            decision = {"action": "reject" if ans.startswith("r") else "approve", "note": "via CLI"}
            inbox.pipeline.resume(jid, decision)
            job = inbox.ledger.get_job(jid)
            _print_job(job, s)
    return 0


def _print_job(job: dict | None, s) -> None:
    if not job:
        return
    c = job.get("counts") or {}
    print(f"\n● {job['name']}  —  {job['status_text']}")
    if job.get("summary"):
        print(f"  {job['summary']}")
    if c:
        print(f"  Findings: {c.get('critical', 0)} critical · {c.get('major', 0)} major · {c.get('minor', 0)} minor")
    rep = s.outbox / job["id"] / "report.md"
    if rep.exists():
        print(f"  Report: {rep}")


def cmd_ask(args) -> int:
    from .ask import answer

    s = load_settings(outbox=args.outbox)
    res = answer(args.question, s)
    print(res["answer"])
    if res.get("sources"):
        print("\nSources:")
        for i, src in enumerate(res["sources"], 1):
            print(f"  [{i}] {src}")
    return 0


def _parse_scenario(text: str) -> dict:
    name, _, changes = text.partition(":")
    if not changes:
        name, changes = text, text
    return {"name": name.strip()[:60], "changes": [c.strip() for c in changes.split(";") if c.strip()]}


def cmd_forecast(args) -> int:
    import time

    from .forecast import DataError, harness
    from .forecast import samples as fsamples

    if args.demo:
        folder = Path(args.out or "forecast-demo")
        made = fsamples.generate(folder / "data")
        path = made[0]
        print(f"  Sample planning data written to {path.parent}")
    elif not args.path:
        print("Give a CSV or Excel file, or use --demo.")
        return 2
    else:
        path = Path(args.path)
    out = Path(args.out or "forecast-demo" if args.demo else args.out or f"{path.stem}-forecast")
    if args.demo:
        out = out / "report"
    hints = {"target": args.target, "horizon": args.horizon}
    try:
        plan, _table, _schema = harness.plan_for(path, hints)
    except DataError as exc:
        print(f"  Cannot forecast {path.name}: {exc}")
        return 1
    for key, val in (("hierarchy", args.hierarchy), ("drivers", args.drivers)):
        if val is not None:
            plan[key] = [x.strip() for x in val.split(",") if x.strip()]
    if args.scenario:
        plan["scenarios"] = [_parse_scenario(x) for x in args.scenario]
    if args.windows:
        plan["windows"] = args.windows
    if args.fix_anomalies:
        plan["clean"]["fix_anomalies"] = True
    t0 = time.time()

    def show(kind, title, detail=None):
        stamp = f"{time.time() - t0:5.1f}s"
        if kind == "forecast_plan" and (detail or {}).get("steps"):
            print(f"\n  {PRODUCT_NAME} forecasting agent · plan for {path.name}")
            for i, st in enumerate((detail or {}).get("steps", []), 1):
                print(f"    {i}. {st['title']}: {st['detail']}")
            print()
        elif kind == "stage":
            print(f"  {stamp}  ▸ {title}")
        elif kind in {"model", "node"}:
            if sys.stdout.isatty() and not args.verbose:
                print(f"\r  {stamp}      {title[:70]:<70}", end="\r", flush=True)
            elif args.verbose:
                print(f"  {stamp}      {title}")
        elif kind in {"score", "select", "scenario", "hierarchy", "driver", "profile", "warning", "explain"}:
            print(f"  {stamp}    {'⚠ ' if kind == 'warning' else ''}{title:<70}")

    s = load_settings() if args.explain else None
    pol = None
    if args.explain:
        from .policy import load_policy

        pol = load_policy()
    try:
        r = harness.run(path, plan, out, on_event=show, settings=s, policy=pol, use_model=bool(args.explain))
    except DataError as exc:
        print(f"  Cannot forecast {path.name}: {exc}")
        return 1
    print("\n  Summary")
    import re as _re
    import textwrap

    print(textwrap.indent(textwrap.fill(_re.sub(r"\s*\[FC\d+\]", "", r["summary"]), 96), "    "))
    print(f"\n  Report: {out / r['outputs']['html']}\n          {out / r['outputs']['report']}\n"
          f"  Excel:  {out / r['outputs']['excel']}\n")
    return 0


def cmd_doctor(args) -> int:
    from . import mcp_bridge
    from .policy import load_policy, policy_path

    s = load_settings(inbox=args.inbox, outbox=args.outbox)
    ok = True
    print(f"{PRODUCT_NAME} doctor\n")
    print(f"  Inbox:   {s.inbox}  ({'exists' if s.inbox.exists() else 'will be created'})")
    print(f"  Outbox:  {s.outbox}")
    print(f"  Model:   {s.describe_model()}")
    if s.provider == "openrouter" and not s.api_key:
        print("  ! OpenRouter selected but no key. Set OPENROUTER_API_KEY or use the setup page.")
        ok = False
    if warning := sqlite_warning():
        print(f"  ! {warning}")
        ok = False
    pol = load_policy()
    print(f"  Policy:  {policy_path()} ({'custom' if policy_path().exists() else 'defaults'}), mode={pol['mode']}")
    for name in ("guardrail", "indexer", "graph"):
        try:
            mcp_bridge.call(name, {"guardrail": "get_guardrail_config", "indexer": "list_sessions",
                                   "graph": "graph_stats"}[name], {}, s, timeout=30)
            print(f"  MCP {name:<9} ok")
        except Exception as exc:
            ok = False
            print(f"  MCP {name:<9} FAILED: {scrub(str(exc))[:120]}")
    try:
        from .forecast import backends, models

        print(f"  Forecasting: {len(models.available())} models" +
              (" (statsforecast installed)" if models.statsforecast_available() else " (install statsforecast for AutoETS/ARIMA)"))
        for b in backends.status():
            if b["state"] != "off":
                print(f"    {b['label']:<22} {b['state']}  · weights {b['weights_licence']}")
    except ImportError:
        print("  Forecasting: unavailable (numpy not installed)")
    print("\nAll good." if ok else "\nSome checks failed (see above).")
    return 0 if ok else 1


def _human_bytes(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def cmd_backup(args) -> int:
    from . import backup

    s = load_settings(outbox=args.outbox)
    path = backup.create(s, Path(args.to).expanduser() if args.to else None, include_outputs=not args.no_outputs)
    print(f"Backup saved: {path} ({_human_bytes(path.stat().st_size)})")
    print("It holds jobs, projects, lessons, recipes, receipts, the knowledge base and graph, settings and policy"
          + ("" if args.no_outputs else ", and the results in the outbox") + ". Never the API key or phone pairings.")
    return 0


def cmd_restore(args) -> int:
    from . import backup

    s = load_settings(outbox=args.outbox)
    try:
        m = backup.inspect(Path(args.zip).expanduser())
    except backup.BackupError as exc:
        print(f"Not restored: {exc}")
        return 1
    print(f"Backup from {m.get('created')}: {len(m['files'])} files, {_human_bytes(m['total_bytes'])}.")
    print("Stop Studio first (Ctrl+C in its window, or make stop) so nothing is writing while files are replaced.")
    if not args.yes:
        if input("Replace this computer's Studio data with the backup? A backup of the current data is saved first. [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Nothing changed.")
            return 1
    try:
        done = backup.restore(s, Path(args.zip).expanduser())
    except backup.BackupError as exc:
        print(f"Not restored: {exc}")
        return 1
    print(f"Restored {done['restored']} files." + (f" The data from before is saved in {done['safety_backup']}." if done["safety_backup"] else ""))
    print("Your API key and inbox folder on this computer were kept. Start Studio again.")
    return 0


def cmd_mcp(args) -> int:
    from . import mcp_server

    def load():
        return load_settings(inbox=args.inbox, outbox=args.outbox)

    s = load()
    mcp_server.use_policy_of(s.outbox)
    if args.config:
        print(mcp_server.config(s, args.inbox))
        return 0
    mcp_server.build(load).run("stdio")  # stdout belongs to the protocol; logging writes to stderr
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="m2lab", description=f"{PRODUCT_NAME}: drop files, get answers.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--inbox", help="Watched folder (default ./inbox)")
        sp.add_argument("--outbox", help="Results folder (default ./outbox)")

    w = sub.add_parser("watch", help="Watch the inbox folder")
    common(w)
    w.add_argument("--reprocess", action="store_true", help="Process files again even if already seen")
    w.set_defaults(fn=cmd_watch)
    st = sub.add_parser("studio", help="Open the web Studio")
    common(st)
    st.add_argument("--port", type=int, default=5001)
    st.add_argument("--no-browser", action="store_true")
    st.set_defaults(fn=cmd_studio)
    d = sub.add_parser("demo", help="Copy sample files into the inbox and watch")
    common(d)
    d.add_argument("--reprocess", action="store_true")
    d.set_defaults(fn=cmd_demo)
    r = sub.add_parser("run", help="Process files or folders once")
    common(r)
    r.add_argument("paths", nargs="+")
    r.add_argument("--hitl", choices=["off", "auto", "always"])
    r.add_argument("--no-input", action="store_true", help="Do not prompt for reviews")
    r.set_defaults(fn=cmd_run)
    a = sub.add_parser("ask", help="Ask the knowledge graph and knowledge base")
    a.add_argument("question")
    a.add_argument("--outbox")
    a.set_defaults(fn=cmd_ask)
    sm = sub.add_parser("samples", help="Write sample files")
    sm.add_argument("target")
    sm.add_argument("--receipt-photos", action="store_true",
                    help="Write three fictional receipt photos (as a phone would take them) instead")
    sm.set_defaults(fn=cmd_samples)
    f = sub.add_parser("forecast", help="Backtest, forecast and explain a time series (CSV or Excel)")
    f.add_argument("path", nargs="?")
    f.add_argument("--demo", action="store_true", help="Use built-in sample planning data")
    f.add_argument("--target", help="Column to forecast (default: detected)")
    f.add_argument("--horizon", type=int, help="Periods ahead (default: by frequency)")
    f.add_argument("--hierarchy", help="Category columns, broadest first, e.g. region,product ('' for none)")
    f.add_argument("--drivers", help="Driver columns, e.g. price,promo ('' for none)")
    f.add_argument("--scenario", action="append", help="What-if, e.g. 'Price up:price +10%%' or 'promo = 1 from 2027-01'")
    f.add_argument("--windows", type=int, help="Backtest windows (default 2-4)")
    f.add_argument("--fix-anomalies", action="store_true", help="Replace anomalies before modelling")
    f.add_argument("--explain", action="store_true", help="Let the configured model rewrite the summary (via the policy gateway)")
    f.add_argument("--out", help="Output folder")
    f.set_defaults(fn=cmd_forecast)
    b = sub.add_parser("backup", help="Save jobs, projects, lessons, graph and settings to a dated zip (never the API key)")
    b.add_argument("--outbox")
    b.add_argument("--to", help="Folder for the zip (default: outbox/backups)")
    b.add_argument("--no-outputs", action="store_true", help="Leave out the reports and Excel files in the outbox")
    b.set_defaults(fn=cmd_backup)
    rs = sub.add_parser("restore", help="Put a backup zip back (stop Studio first)")
    rs.add_argument("zip")
    rs.add_argument("--outbox")
    rs.add_argument("--yes", action="store_true", help="Do not ask before replacing")
    rs.set_defaults(fn=cmd_restore)
    mc = sub.add_parser("mcp", help="Let Claude Desktop or another MCP app read your projects (read-only)")
    common(mc)
    mc.add_argument("--config", action="store_true", help="Print the lines to paste into the app's settings, and stop")
    mc.set_defaults(fn=cmd_mcp)
    dr = sub.add_parser("doctor", help="Check the setup")
    common(dr)
    dr.set_defaults(fn=cmd_doctor)
    args = p.parse_args(argv)
    _setup_logging(args.verbose)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
