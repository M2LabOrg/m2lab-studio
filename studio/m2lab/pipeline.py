"""The inbox pipeline as a LangGraph state graph, with human-in-the-loop.

The graph is built from a *recipe* (see ``recipes.py``): an ordered list of
steps the user can read and tweak. The default "Smart inbox" recipe is:

    read ─► privacy ─► checks ─► agent ─► approval ─► export ─► knowledge ─► graph
                                              │ interrupt()
                                              ▼
                                   waits for Approve / Edit / Reject
                                   (state saved in a SQLite checkpointer,
                                    so it survives restarts)

* **extract**   universal deterministic extraction (any file type)
* **guard**     the guardrail MCP server redacts PII and secrets from the text the
                model will see; prompt-injection heuristics flag suspicious files
* **triage**    deterministic type guess, rule-based findings, cross-file and
                history checks against the knowledge graph
* **agent**     the Deep Agent classifies, corrects, reviews and links (skipped in
                offline mode or when the policy gateway blocks the call)
* **review_gate** ``interrupt()`` when a human should look: critical findings,
                uncertain classification, injection signals, or HITL=always
* **publish**   JSON + Excel + cited report, index into the knowledge base (indexer
                MCP) and the knowledge graph. Nothing is published if rejected.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import traceback
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import connections
from . import expenses as exp
from . import lessons, mcp_bridge, outputs, recipes, rules
from . import policy as pol
from .extract import extract_file
from .graph_store import GraphStore
from .ledger import Ledger, JobCancelled
from .settings import REPO_ROOT, Settings

log = logging.getLogger("m2lab.pipeline")


class JobState(TypedDict, total=False):
    job_id: str
    name: str
    rel_root: str
    sources: list[list[str]]        # [[abs_path, rel_path], ...]
    job_dir: str
    files: list[dict]
    findings: list[dict]
    corrections: list[dict]
    agent_facts: list[dict]
    summary: str
    mode: str
    mode_label: str
    agent_stats: dict
    guard: dict
    review: dict
    status: str
    outputs: dict
    recipe: dict
    forecast_plans: dict
    forecasts: dict


class Pipeline:
    def __init__(self, settings: Settings, ledger: Ledger | None = None, graph: GraphStore | None = None,
                 model=None):
        self.s = settings
        self.ledger = ledger or Ledger(settings.ledger_db)
        self.graph = graph or GraphStore(settings.graph_db)
        self.model = model  # injectable for tests
        settings.state_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(settings.checkpoint_db, check_same_thread=False)
        self.checkpointer = SqliteSaver(self._conn)
        self._graphs: dict[str, Any] = {}
        self.book = recipes.RecipeBook(settings.state_dir)
        self.expenses = exp.Expenses(settings.expenses_db)

    # ── helpers ─────────────────────────────────────────────────────────────
    def ev(self, job_id: str):
        def emit(kind: str, title: str, detail: dict | None = None):
            self.ledger.event(job_id, kind, title, detail or {})
        return emit

    NODE_FOR_STEP = {"read": "extract", "privacy": "guard", "checks": "triage", "agent": "agent",
                     "approval": "review_gate", "export": "export", "knowledge": "knowledge", "graph": "graph_link",
                     "forecast_plan": "forecast_plan", "forecast": "forecast_run"}

    def graph_for(self, recipe: dict):
        """Compile (and cache) the LangGraph for a recipe's step order."""
        ids = [st["id"] for st in recipe["steps"]]
        implicit_gate = "approval" not in ids
        if implicit_gate:
            # Every recipe can still stop a file that tries to instruct an AI before anything is published,
            # even one without an approval step (the gate then holds only for that; see review_gate).
            cut = next((i for i, sid in enumerate(ids) if sid in {"export", "knowledge", "graph"}), len(ids))
            ids = ids[:cut] + ["approval"] + ids[cut:]
        key = json.dumps(ids)
        if key not in self._graphs:
            g = StateGraph(JobState)
            order = [self.NODE_FOR_STEP[sid] for sid in ids] + ["finalize"]
            for step_id, node in zip(ids + ["finalize"], order):
                silent = implicit_gate and step_id == "approval"  # not a recipe step: no progress events
                g.add_node(node, getattr(self, node) if silent else self._step(step_id, getattr(self, node)))
            g.add_edge(START, order[0])
            for a, b in zip(order, order[1:]):
                g.add_edge(a, b)
            g.add_edge(order[-1], END)
            self._graphs[key] = g.compile(checkpointer=self.checkpointer)
        return self._graphs[key]

    def _step(self, step_id: str, fn):
        """Wrap a node so the UI sees which worker is busy."""
        meta = recipes.STEPS.get(step_id, {"title": "Finishing", "worker": "Publisher"})

        def run(state: JobState):
            self.ledger.event(state["job_id"], "step", meta["title"], {"step": step_id, "worker": meta["worker"], "state": "running"})
            out = fn(state)
            self.ledger.event(state["job_id"], "step", meta["title"], {"step": step_id, "worker": meta["worker"], "state": "done"})
            return out

        run.__name__ = f"step_{step_id}"
        return run

    def _params(self, state: JobState, step_id: str) -> dict:
        for st in state.get("recipe", {}).get("steps", []):
            if st["id"] == step_id:
                return st.get("params", {})
        return {}

    def _model_settings(self, state: JobState) -> Settings:
        """The model that does the thinking for this job: the one in Settings, or a connection chosen for reviews."""
        return self.s if self.model is not None else connections.pick(self.s, "review", state.get("rel_root"))

    def _lessons(self, s: Settings, policy: dict) -> list[dict]:
        """What was learned from past edits. A lesson can quote the file it came from, so with folder rules, one
        that came from a folder this model may not read is left out."""
        items = lessons.load(self.s.state_dir)
        if not policy.get("folders"):
            return items
        may: dict[str, bool] = {}

        def allowed(job_id: str) -> bool:
            if job_id not in may:
                row = self.ledger.get_job(job_id)
                try:
                    rel = Path(row["source"]).resolve().relative_to(self.s.inbox.resolve()).as_posix() if row else None
                except (OSError, ValueError):
                    rel = None
                may[job_id] = rel is not None and pol.decide(policy, s.provider, s.model, rel).allowed
            return may[job_id]

        return [x for x in items if all(allowed(str(src).split("/")[0]) for src in x.get("sources") or [])]

    # ── nodes ───────────────────────────────────────────────────────────────
    def extract(self, state: JobState) -> dict:
        job_id = state["job_id"]
        self.ledger.set_status(job_id, "extracting")
        job_dir = Path(state["job_dir"])
        job_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for i, (abs_path, rel) in enumerate(state["sources"], start=1):
            fid = f"F{i}"
            fx = extract_file(Path(abs_path), fid, job_dir, rel_path=rel)
            fx["previews_abs"] = [str(job_dir / p) for p in fx["previews"]]
            t, conf, why = rules.guess_type(fx)
            fx.update({"doc_type": t, "doc_type_confidence": round(conf, 2), "doc_type_rationale": why,
                       "skill": rules.SKILL_FOR_TYPE[t]})
            _receipt_fields(fx)
            # checked here, not only in the privacy step, so every recipe sees it
            fx["injection_signals"] = pol.injection_signals("\n".join(e["text"] for e in fx["evidence"]))
            files.append(fx)
            self.ledger.event(job_id, "extract", f"Read {fx['name']}", {
                "file_id": fid, "kind": fx["kind"], "pages": fx["page_count"],
                "title_block": len(fx["title_block"]), "dimensions": len(fx["dimensions"]), "bom": len(fx["bom"]),
                "revisions": len(fx["revisions"]), "tables": len(fx["tables"]), "warnings": fx["warnings"][:3],
                "previews": fx["previews"]})
        return {"files": files}

    def guard(self, state: JobState) -> dict:
        job_id = state["job_id"]
        self.ledger.set_status(job_id, "checking")
        policy = pol.load_policy()
        files = state["files"]
        total: dict[str, int] = {}
        sep = "\n␞\n"  # record separator, never in normal text
        todo = []  # (file, texts) that need redaction
        for fx in files:
            texts = [e["text"] for e in fx["evidence"]]
            fx["injection_signals"] = pol.injection_signals("\n".join(texts))
            if self.s.redact and texts:
                todo.append((fx, texts))
        args = [{"text": sep.join(t), "redact_pii": True, "redact_secrets": True} for _, t in todo]
        outs = self._guardrail_redact(job_id, args) if todo and mcp_bridge.available("guardrail") else [None] * len(todo)
        sources = set()
        for (fx, texts), out in zip(todo, outs):
            redacted = None
            if out is not None:
                body = out.split("─" * 50)[-1].split("\n", 1)[-1] if "─" * 50 in out else out
                parts = body.split(sep)
                if len(parts) == len(texts):
                    redacted = parts
            sources.add("guardrail MCP server" if redacted else "local patterns")
            for i, e in enumerate(fx["evidence"]):
                base = redacted[i] if redacted else e["text"]
                text, counts = pol.redact_text(base, policy)  # policy extras (custom patterns) on top
                if text != e["text"]:
                    e["llm_text"] = text
                    n = max(sum(counts.values()), 1)
                    total["values"] = total.get("values", 0) + n
        via = " and ".join(sorted(sources)) or "local patterns"
        guard = {"redacted_values": total.get("values", 0), "via": via,
                 "injection": {f["file_id"]: f["injection_signals"] for f in files if f["injection_signals"]}}
        msg = (f"{guard['redacted_values']} sensitive value(s) will be hidden from the model ({via})"
               if guard["redacted_values"] else "No personal data or secrets found")
        self.ledger.event(job_id, "guard", msg, guard)
        if guard["injection"]:
            self.ledger.event(job_id, "warning", "Text that looks like instructions to an AI was found in a file", guard["injection"])
        return {"files": files, "guard": guard}

    def _guardrail_redact(self, job_id: str, args: list[dict]) -> list[str | None]:
        """Redact every file on one guardrail session; per-file calls if the batch fails.

        A file whose call fails gets None, so the caller falls back to local patterns
        for that file only.
        """
        try:
            return mcp_bridge.call_many("guardrail", [("redact_sensitive_data", a) for a in args], self.s)
        except Exception as exc:
            self.ledger.event(job_id, "warning", "Guardrail batch failed, retrying file by file", {"error": str(exc)[:200]})
        outs: list[str | None] = []
        for a in args:
            try:
                outs.append(mcp_bridge.call("guardrail", "redact_sensitive_data", a, self.s))
            except Exception as exc:
                self.ledger.event(job_id, "warning", "Guardrail server unavailable, using local patterns", {"error": str(exc)[:200]})
                outs.append(None)
        return outs

    def triage(self, state: JobState) -> dict:
        files, findings = state["files"], []
        for fx in files:
            t, conf, why = fx["doc_type"], fx["doc_type_confidence"], fx["doc_type_rationale"]
            if t in {"engineering_drawing", "cad_model"}:
                findings += rules.drawing_findings(fx)
                findings += rules.history_findings(fx, self.graph, start=100)
            elif t == "receipt":
                findings += rules.receipt_findings(fx, start=300, duplicate_of=self.expenses.find_duplicate(fx))
            elif fx["bom"]:
                findings += rules.bom_findings(fx)
            if fx["tables"]:
                findings += rules.data_findings(fx, start=200)
            if fx.get("injection_signals"):
                findings.append({"id": f"{fx['file_id']}:S1", "severity": "major", "category": "security",
                                 "title": "File contains text that tries to instruct an AI",
                                 "detail": "Possible prompt injection: " + "; ".join(fx["injection_signals"][:3]) +
                                           ". The agent treats it as data, but a human should check this file.",
                                 "evidence": [fx["evidence"][0]["id"]] if fx["evidence"] else [],
                                 "recommendation": "Check where this file came from.", "origin": "rules"})
            self.ledger.event(state["job_id"], "classify", f"{fx['name']} looks like a {rules.DOC_TYPES[t].lower()}",
                              {"file_id": fx["file_id"], "doc_type": t, "confidence": round(conf, 2), "rationale": why, "by": "rules"})
        findings += rules.cross_file_findings(files)
        step_ids = {st["id"] for st in state.get("recipe", {}).get("steps", [])}
        for fx in files:
            if fx["doc_type"] == "time_series" and "forecast" not in step_ids:
                findings.append({"id": f"{fx['file_id']}:TS1", "severity": "info", "category": "other",
                                 "title": f"{fx['name']} looks like a time series you can forecast",
                                 "detail": fx["doc_type_rationale"] + " Use the 'Forecast and plan' recipe, or drop it in "
                                           "the forecast/ folder, for a backtested forecast with ranges and what-if scenarios.",
                                 "evidence": [fx["evidence"][0]["id"]] if fx["evidence"] else [],
                                 "recommendation": "Run the Forecast and plan recipe.", "origin": "rules"})
        findings = list(state.get("findings", [])) + findings
        for x in findings:
            self.ledger.event(state["job_id"], "finding", f"[{x['severity']}] {x['title']}", {"origin": "rules"})
        return {"files": files, "findings": findings}

    def agent(self, state: JobState) -> dict:
        job_id = state["job_id"]
        s = self._model_settings(state)
        policy = connections.policy_for(s, pol.load_policy())
        if not s.agent_enabled and self.model is None:
            self.ledger.event(job_id, "mode", "Offline mode: rules only. Connect a model in Settings for the full agent.", {})
            return {"mode": "offline", "mode_label": "Offline (rules only)"}
        decision = pol.decide(policy, s.provider, s.model, state.get("rel_root"))
        if decision.allowed and self._params(state, "agent").get("local_only") and s.provider not in pol.LOCAL_PROVIDERS:
            decision = pol.Decision(allowed=False, reason="This recipe keeps files on this computer, and the model is a cloud model",
                                    rule="recipe:local_only")
        if not decision.allowed and self.model is None:
            self.ledger.event(job_id, "gateway", f"Policy gateway: {decision.reason}", {"rule": decision.rule})
            pol.audit({"job": job_id, "provider": s.provider, "model": s.model, "blocked": True,
                       "reason": decision.reason}, policy)
            return {"mode": "blocked", "mode_label": f"Agent blocked by policy ({decision.rule})"}
        self.ledger.set_status(job_id, "thinking", s.describe_model())
        from .agent import JobContext, run_agent

        files, findings = state["files"], list(state["findings"])
        ctx = JobContext(job_id, files, findings, self.graph, self.ev(job_id))
        if self.s.learn:  # lessons from the user's own dismissals and edits, kept on this computer
            try:
                ctx.lessons = lessons.for_prompt(self._lessons(s, policy), files, policy)
            except Exception as exc:  # never let a broken lessons file stop a job
                log.warning("Could not read lessons: %s", exc)
        extra_tools = []
        params = self._params(state, "agent")
        ctx.instructions = params.get("instructions", "")
        if (s.use_document_mcp or "document" in params.get("tools", [])) and mcp_bridge.available("document"):
            import asyncio

            try:
                extra_tools = asyncio.run(mcp_bridge.aload_tools(
                    ["document"], self.s, allow={"extract_pdf_tables", "analyze_pdf_structure", "extract_word_tables"}))
            except Exception:
                extra_tools = []
        try:
            result = run_agent(ctx, s, policy, Path(state["job_dir"]) / "workspace", state.get("rel_root"),
                               model=self.model, extra_tools=extra_tools)
        except pol.PolicyViolation as exc:
            self.ledger.event(job_id, "gateway", f"Policy gateway stopped the agent: {exc}", {})
            return {"mode": "blocked", "mode_label": "Agent stopped by policy", "findings": findings, "files": files}
        except Exception as exc:  # model/network failure: keep the rule-based results
            quiet = "Timeout" in type(exc).__name__ or "timed out" in str(exc).lower()
            said = connections.plain_words(exc)
            why = said.rstrip(".") if said else "The model did not answer in time" if quiet else f"The model call failed ({type(exc).__name__})"
            self.ledger.event(job_id, "warning", f"{why}. This file was checked by the rules only. Run it again later, or choose another model in Settings." if said
                              else f"{why}, so this file was checked by the rules only. Run it again, or add a backup model in Settings.", {"error": str(exc)[:500]})
            return {"mode": "degraded", "mode_label": "Rules only: the model did not answer" if quiet
                    else "Rules only: the model call failed", "findings": findings, "files": files}
        for fid, c in result["classifications"].items():
            for fx in files:
                if fx["file_id"] == fid:
                    fx.update({"doc_type": c["doc_type"], "doc_type_confidence": round(c["confidence"], 2),
                               "doc_type_rationale": c["rationale"], "skill": c["skill"], "classified_by": "agent"})
                    _receipt_fields(fx)
        return {"files": files, "findings": ctx.findings, "corrections": result["corrections"],
                "agent_facts": result["facts"], "summary": result["summary"], "mode": "agent",
                "mode_label": s.describe_model(),
                "agent_stats": {k: result[k] for k in ("calls", "tokens_in", "tokens_out")}}

    def review_gate(self, state: JobState) -> dict:
        """Hold the job for a person when something needs a look; apply what they decide."""
        reasons = self._review_reasons(state)
        if self.s.hitl == "off" or not reasons:
            return {"review": {"action": "auto", "note": ""}}
        payload = self._hold_for_review(state, reasons)
        decision = interrupt(payload)  # ← pauses here until a human answers
        decision = decision if isinstance(decision, dict) else {"action": str(decision)}
        files, out_plans = self._apply_review_edits(state, decision)
        # the reviewer's verdict on each issue, and the notes they put on the pages
        verdicts = {v["finding_id"]: v for v in decision.get("verdicts", []) or [] if isinstance(v, dict) and v.get("finding_id")}
        findings = [dict(x, review=verdicts[x["id"]]) if x.get("id") in verdicts else x for x in state["findings"]]
        markups = [m for m in decision.get("markups", []) or [] if isinstance(m, dict)][:200]
        if verdicts and self.s.learn:
            try:
                lessons.observe_all(self.s.state_dir, state["job_id"], findings, files)
            except Exception as exc:
                log.warning("Could not save lessons: %s", exc)
        self.ledger.event(state["job_id"], "review", f"You chose: {decision.get('action', 'approve')}",
                          {"note": decision.get("note", "")[:500], "verdicts": len(verdicts), "markups": len(markups)})
        return {"files": files, "findings": findings,
                "review": {"action": decision.get("action", "approve"), "note": decision.get("note", "")[:500],
                           "verdicts": list(verdicts.values()), "markups": markups},
                "forecast_plans": out_plans}

    def _review_reasons(self, state: JobState) -> list[str]:
        """Why this job should wait for a person (empty: it can go on)."""
        reasons = []
        if any(x["severity"] == "critical" for x in state["findings"]):
            reasons.append("Critical issues were found")
        uncertain = [f["name"] for f in state["files"] if (f.get("doc_type_confidence") or 0) < 0.6]
        if uncertain:
            reasons.append(f"Not sure what {', '.join(uncertain[:3])} is")
        injection = any(f.get("injection_signals") for f in state["files"])
        if injection:
            reasons.append("A file contains text that tries to instruct an AI")
        plans = state.get("forecast_plans") or {}
        if plans:
            reasons.append("Approve the forecast plan")
        when = self._params(state, "approval").get("when", "auto")
        if not any(st["id"] == "approval" for st in state.get("recipe", {}).get("steps", [])):
            when = "flagged"  # the recipe has no approval step: hold only a file that tries to instruct an AI
            reasons = [r for r in reasons if r.startswith("A file contains text")]
        if when != "flagged" and (self.s.hitl == "always" or when == "always"):
            if any(f.get("doc_type") == "receipt" for f in state["files"]):
                reasons.append("Check what was read before it goes into the expense report")
            else:
                reasons.append("This recipe asks you to approve every drop")
        return reasons

    def _hold_for_review(self, state: JobState, reasons: list[str]) -> dict:
        """Record what the reviewer will see and mark the job as waiting."""
        plans = state.get("forecast_plans") or {}
        payload = {
            "job_id": state["job_id"],
            "reasons": reasons,
            "files": [{"file_id": f["file_id"], "name": f["name"], "rel_path": f.get("rel_path"), "kind": f.get("kind"),
                       "doc_type": f.get("doc_type"),
                       "confidence": f.get("doc_type_confidence"),
                       "title_block": {k: v["value"] for k, v in f["title_block"].items()},
                       # where each cited value came from, so evidence chips work before approval
                       "evidence": {e["id"]: e.get("loc", "") for e in f.get("evidence", [])[:2000]}}
                      for f in state["files"]],
            "critical": [x["title"] for x in state["findings"] if x["severity"] == "critical"],
            # what was found so far, so the reviewer sees it before anything is published
            "findings": [{k: x.get(k) for k in ("id", "severity", "category", "title", "detail", "evidence",
                                                "recommendation", "origin")} for x in state["findings"][:100]],
        }
        if plans:
            payload["forecast_plans"] = {fid: {"file": p["file"], "plan": p["plan"], "steps": p["steps"],
                                               "columns": p["columns"], "numeric": p["numeric"]} for fid, p in plans.items()}
        self.ledger.update(state["job_id"], review=payload)
        # Keep what was read so far, so the reviewer can see each file next to the fields
        try:
            job_dir = Path(state["job_dir"])
            job_dir.mkdir(parents=True, exist_ok=True)
            (job_dir / "pending.json").write_text(json.dumps({
                "files": [{k: v for k, v in f.items() if k != "previews_abs"} for f in state["files"]],
                "findings": payload["findings"]}, default=str))
        except OSError as exc:  # the review still works without the viewer
            log.warning("Could not save review data: %s", exc)
        self.ledger.set_status(state["job_id"], "needs_review", "; ".join(reasons))
        return payload

    def _apply_review_edits(self, state: JobState, decision: dict) -> tuple[list[dict], dict]:
        """The reviewer's corrections to document types, title blocks and forecast plans."""
        plans = state.get("forecast_plans") or {}
        files = state["files"]
        for edit in decision.get("edits", []) or []:
            for f in files:
                if f["file_id"] == edit.get("file_id"):
                    if edit.get("doc_type") in rules.DOC_TYPES:
                        f["doc_type"], f["doc_type_confidence"], f["classified_by"] = edit["doc_type"], 1.0, "human"
                        _receipt_fields(f)
                    for k, v in (edit.get("title_block") or {}).items():
                        k = str(k)[:40]
                        if v in (None, ""):
                            continue
                        prev = f["title_block"].get(k, {})
                        f["title_block"][k] = {"value": str(v)[:200], "evidence": prev.get("evidence", ""),
                                               "loc": prev.get("loc", ""), "by": "human"}
        out_plans = dict(plans)
        for fid, edit in (decision.get("forecast_plans") or {}).items():
            if fid in out_plans and isinstance(edit, dict):
                from .forecast import plan as fplan

                cur = out_plans[fid]
                new = fplan.normalize({**cur["plan"], **edit}, cur["columns"], cur["numeric"])
                out_plans[fid] = {**cur, "plan": new, "steps": fplan.describe(new), "edited": True}
                self.ledger.event(state["job_id"], "forecast_plan", f"You changed the forecast plan for {cur['file']}",
                                  {"file_id": fid, "steps": out_plans[fid]["steps"]})
        return files, out_plans

    # ── forecasting ─────────────────────────────────────────────────────────
    def _forecastable(self, state: JobState) -> list[tuple[dict, str]]:
        out = []
        for fx, (abs_path, _rel) in zip(state["files"], state["sources"]):
            if fx["kind"] in {"spreadsheet", "csv"} and (fx.get("doc_type") == "time_series" or rules.time_series_signal(fx)):
                out.append((fx, abs_path))
        return out

    def forecast_plan(self, state: JobState) -> dict:
        from .forecast import data as fdata, harness as fh, plan as fplan

        job_id = state["job_id"]
        emit = self.ev(job_id)
        self.ledger.set_status(job_id, "planning", "Planning the forecast")
        params = self._params(state, "forecast_plan")
        hints = {"target": params.get("target") or None, "horizon": params.get("horizon") or None}
        s = self._model_settings(state)
        policy = connections.policy_for(s, pol.load_policy())
        plans = {}
        candidates = self._forecastable(state)
        if not candidates:
            emit("forecast", "No dated numbers found to forecast", {})
        for fx, abs_path in candidates:
            try:
                plan, table, schema = fh.plan_for(Path(abs_path), hints)
            except fdata.DataError as exc:
                emit("warning", f"{fx['name']}: cannot forecast ({exc})", {"file_id": fx["file_id"]})
                continue
            if params.get("scenarios"):
                plan["scenarios"] = [{"name": c, "changes": [c]} for c in params["scenarios"]]
            plan = fplan.normalize(plan, table.columns, schema.numeric)
            emit("forecast_plan", f"Drafted a forecast plan for {fx['name']}: {plan['target']}, {plan['horizon']} periods ahead",
                 {"file_id": fx["file_id"], "steps": fplan.describe(plan), "rationale": plan["rationale"]})
            if s.agent_enabled or self.model is not None:
                plan, note = fplan.refine_with_model(plan, schema, s, policy, job_id, emit,
                                                     rel_path=state.get("rel_root"))
                if note != "ok":
                    emit("gateway" if note.startswith("blocked") else "mode",
                         f"Kept the drafted plan ({note})", {"file_id": fx["file_id"]})
            plans[fx["file_id"]] = {"file": fx["name"], "path": abs_path, "plan": plan, "steps": fplan.describe(plan),
                                    "columns": table.columns, "numeric": schema.numeric}
        return {"forecast_plans": plans}

    def forecast_run(self, state: JobState) -> dict:
        from .forecast import charts as fcharts, harness as fh

        job_id = state["job_id"]
        emit = self.ev(job_id)
        if self._rejected(state):
            emit("forecast", "Forecast skipped: the plan was rejected", {})
            return {"forecasts": {}}
        self.ledger.set_status(job_id, "forecasting", "Backtesting and forecasting")
        s = self._model_settings(state)
        policy = connections.policy_for(s, pol.load_policy())
        use_model = s.agent_enabled and pol.decide(policy, s.provider, s.model, state.get("rel_root")).allowed
        findings = list(state.get("findings", []))
        by_id = {f["file_id"]: f for f in state["files"]}
        out = {}
        for fid, entry in (state.get("forecast_plans") or {}).items():
            fx = by_id.get(fid)
            ev_ids = [fx["evidence"][0]["id"]] if fx and fx["evidence"] else []
            rel_dir = f"forecast/{fid}"
            try:
                r = fh.run(Path(entry["path"]), entry["plan"], Path(state["job_dir"]) / rel_dir, on_event=emit,
                           settings=s, policy=policy, use_model=use_model, job_id=job_id)
            except Exception as exc:
                emit("warning", f"Could not forecast {entry['file']}: {exc}", {"error": str(exc)[:300]})
                findings.append({"id": f"{fid}:FC0", "severity": "minor", "category": "data_quality",
                                 "title": f"Could not forecast {entry['file']}", "detail": str(exc)[:500],
                                 "evidence": ev_ids, "recommendation": "Check the date and number columns.", "origin": "rules"})
                continue
            best = r["backtest"]["models"][r["best"]]
            out[fid] = {"file": entry["file"], "target": r["plan"]["target"], "summary": r["summary"],
                        "summary_by": r["summary_by"], "best": r["best"], "best_label": best["label"],
                        "mase": best["mase"], "mape": best.get("mape"), "coverage_80": best.get("coverage_80"),
                        "horizon": len(r["forecast"]["values"]), "forecast_total": sum(r["forecast"]["values"]),
                        "first_period": r["forecast"]["labels"][0], "last_period": r["forecast"]["labels"][-1],
                        "facts": r["facts"], "scenarios": [{k: s.get(k) for k in ("name", "total", "difference_pct", "error")}
                                                           for s in r["scenarios"]],
                        "anomalies": [a["label"] for a in r["profile"].get("anomalies", [])],
                        "outputs": {k: f"{rel_dir}/{v}" for k, v in r.get("outputs", {}).items()},
                        "chart": fcharts.chart_data(r)}
            n = 0

            def add(sev, cat, title, detail, rec=""):
                nonlocal n
                n += 1
                findings.append({"id": f"{fid}:FC{n}", "severity": sev, "category": cat, "title": title, "detail": detail,
                                 "evidence": ev_ids, "recommendation": rec, "origin": "rules"})

            if best["mase"] >= 1:
                add("major", "data_quality", f"{entry['file']}: no model beat the seasonal naive benchmark",
                    f"Best MASE {best['mase']:.2f}. The history may be too short or too noisy for a reliable forecast.",
                    "Treat the forecast as a rough guide; add history or drivers.")
            if r["profile"].get("anomalies"):
                add("minor", "data_quality", f"{entry['file']}: {len(r['profile']['anomalies'])} anomal"
                    f"{'y' if len(r['profile']['anomalies']) == 1 else 'ies'} in the history",
                    "Unusual periods: " + ", ".join(out[fid]["anomalies"][:8]) + ". They are flagged, not removed.",
                    "Check whether these were one-off events.")
            if best.get("coverage_80") is not None and best["coverage_80"] < 65:
                add("minor", "data_quality", f"{entry['file']}: forecast ranges may be too narrow",
                    f"Only {best['coverage_80']:.0f}% of past actuals fell inside the 80% range in the backtest.")
            for w in r.get("licence_warnings", []):
                add("major", "other", "Non-commercial model used", w, "Disable the backend for commercial work.")
        return {"forecasts": out, "findings": findings}

    def _job(self, state: JobState) -> dict:
        files = state["files"]
        rejected = state.get("review", {}).get("action") == "reject"
        return {
            "job_id": state["job_id"], "name": state["name"], "processed_at": time.strftime("%Y-%m-%d %H:%M"),
            "status": "rejected" if rejected else "done", "mode": state.get("mode", "offline"),
            "mode_label": state.get("mode_label", "Rules only"), "files": files, "findings": state.get("findings", []),
            "corrections": state.get("corrections", []),
            "summary": state.get("summary") or _forecast_summary(state) or _fallback_summary(files, state.get("findings", [])),
            "review": state.get("review"), "guard": state.get("guard"), "agent_stats": state.get("agent_stats", {}),
            "recipe": {"id": state.get("recipe", {}).get("id"), "name": state.get("recipe", {}).get("name")},
            "forecasts": state.get("forecasts") or {},
        }

    def _rejected(self, state: JobState) -> bool:
        return state.get("review", {}).get("action") == "reject"

    def export(self, state: JobState) -> dict:
        self.ledger.set_status(state["job_id"], "publishing")
        job_dir = Path(state["job_dir"])
        job = self._job(state)
        outputs.write_json(job, job_dir / "result.json")
        outputs.write_excel(job, job_dir / "extraction.xlsx")
        outputs.write_report(job, job_dir / "report.md")
        out = dict(state.get("outputs") or {})
        out.update({"report": "report.md", "excel": "extraction.xlsx", "json": "result.json"})
        if state.get("forecasts"):
            out["forecasts"] = {fid: f["outputs"] for fid, f in state["forecasts"].items()}
        trips = self._expenses(state)
        if trips:
            out["expenses"] = trips
        return {"outputs": out}

    def _expenses(self, state: JobState) -> list[str]:
        """Add the receipts of this drop to their trip's expense report (never when the drop was rejected)."""
        if self._rejected(state):
            return []
        review = state.get("review") or {}
        reviewed = review.get("action") in {"approve", "edit"}
        trips = []
        for fx in state["files"]:
            if fx.get("doc_type") != "receipt":
                continue
            try:
                row = self.expenses.record(fx, state["job_id"], reviewed, preview=(fx.get("previews") or [""])[0])
                self.expenses.write_reports(row["trip"], self.s.outbox)
            except Exception as exc:  # the job's own report is already written
                self.ledger.event(state["job_id"], "warning", "Could not add the receipt to the expense report",
                                  {"error": str(exc)[:300]})
                continue
            name = self.expenses.trip(row["trip"])["name"]
            amount = f"{row['total']:.2f} {row['currency']}".strip() if row["total"] is not None else "no total"
            self.ledger.event(state["job_id"], "expense", f"Added {row['merchant'] or fx['name']} ({amount}) to “{name}”",
                              {"trip": row["trip"], "file_id": fx["file_id"]})
            if row["trip"] not in trips:
                trips.append(row["trip"])
        return trips

    def knowledge(self, state: JobState) -> dict:
        out = dict(state.get("outputs") or {})
        if self._rejected(state):
            return {"outputs": out}
        try:
            out["kb_chunks"] = self._index_kb(self._job(state))
            self.ledger.event(state["job_id"], "index", f"Added {out['kb_chunks']} passage(s) to the knowledge base",
                              {"session": self.s.kb_session})
        except Exception as exc:
            self.ledger.event(state["job_id"], "warning", "Could not add to the knowledge base", {"error": str(exc)[:300]})
        return {"outputs": out}

    def graph_link(self, state: JobState) -> dict:
        out = dict(state.get("outputs") or {})
        if self._rejected(state):
            return {"outputs": out}
        from . import graph_build as gb

        facts = []
        proj = None
        try:
            from .projects import Projects

            src = (state.get("sources") or [[""]])[0][0]
            proj = gb.project_name(src, self.s.inbox, Projects(self.s.state_dir / "projects.db", self.s.inbox))
        except Exception:
            proj = None
        for fx in state["files"]:
            facts += rules.graph_facts(fx) + gb.document_facts(fx) + gb.project_facts(fx, proj)
        facts += gb.tidy_agent_facts(state.get("agent_facts", []), state["files"])
        n = self.graph.add_facts(facts, job_id=state["job_id"])
        out["graph_facts"] = n
        self.ledger.event(state["job_id"], "graph", f"Linked {n} fact(s) in the knowledge graph", {"facts": n})
        return {"outputs": out}

    def finalize(self, state: JobState) -> dict:
        job = self._job(state)
        job_dir = Path(state["job_dir"])
        if (job_dir / "result.json").exists():  # refresh with final outputs info
            job["outputs"] = state.get("outputs", {})
            outputs.write_json(job, job_dir / "result.json")
        counts = {s: sum(1 for x in job["findings"] if x["severity"] == s) for s in ("critical", "major", "minor", "info")}
        counts["files"] = len(job["files"])
        self.ledger.update(state["job_id"], summary=job["summary"], counts=counts, mode=job["mode_label"],
                           doc_types=[f.get("doc_type") for f in job["files"]])
        self.ledger.set_status(state["job_id"], job["status"])
        return {"status": job["status"]}

    # ── knowledge base (existing indexer MCP server → cited chat) ───────────
    def _index_kb(self, job: dict) -> int:
        calls: list[tuple[str, dict]] = []
        sessions = mcp_bridge.parse_json(mcp_bridge.pooled_call("indexer", "list_sessions", {}, self.s))
        known = {s.get("session_id") for s in (sessions.get("sessions") or sessions.get("data", {}).get("sessions") or [])} \
            if isinstance(sessions, dict) else set()
        if self.s.kb_session not in known:
            calls.append(("create_session", {"session_id": self.s.kb_session,
                                              "metadata": json.dumps({"source": "m2lab-inbox"})}))
        total = 0
        for f in job["files"]:
            chunks = []
            tb = "; ".join(f"{k.replace('_', ' ')}: {v['value']}" for k, v in f["title_block"].items())
            head = f"{f['name']} — {rules.DOC_TYPES.get(f.get('doc_type'), '')}. {tb}"
            chunks.append({"content": head, "source_ref": "summary", "metadata": {"job": job["job_id"]}})
            if f["bom"]:
                chunks.append({"content": f"Bill of materials of {f['name']}:\n" + "\n".join(
                    f"item {r.get('item')}: {r.get('part_number')} {r.get('description')} qty {r.get('qty')}" for r in f["bom"][:200]),
                    "source_ref": f["bom"][0].get("loc", "BOM")})
            if f["revisions"]:
                chunks.append({"content": f"Revision history of {f['name']}:\n" + "\n".join(
                    f"rev {r['rev']} {r['date']}: {r['description']}" for r in f["revisions"]),
                    "source_ref": f["revisions"][0].get("loc", "revisions")})
            mine = [x for x in job["findings"] if any(e.startswith(f["file_id"] + ":") for e in x["evidence"])]
            if mine:
                chunks.append({"content": f"Review findings for {f['name']}:\n" + "\n".join(
                    f"[{x['severity']}] {x['title']}. {x['detail']}" for x in mine), "source_ref": "review report"})
            for e in f["evidence"]:
                if e["kind"] == "text":
                    chunks.append({"content": e["text"], "source_ref": e.get("label") or e.get("loc", "")})
            fc = (job.get("forecasts") or {}).get(f["file_id"])
            if fc:
                chunks.append({"content": f"Forecast of {fc['target']} in {f['name']} for {fc['first_period']} to "
                                          f"{fc['last_period']}: {fc['summary']}\n" + "\n".join(
                                              f"[{x['id']}] {x['text']}" for x in fc["facts"]),
                               "source_ref": fc["outputs"].get("report", "forecast report")})
            # replace: a file run again (rerun, or changed and dropped again) must not leave duplicate passages
            calls.append(("index_chunks", {"session_id": self.s.kb_session, "file_path": f["path"], "chunks": chunks,
                                           "replace": True}))
            total += len(chunks)
        mcp_bridge.pooled_call_many("indexer", calls, self.s)
        _register_kb_session(self.s, total)
        return total

    # ── running ─────────────────────────────────────────────────────────────
    def run(self, job_id: str, name: str, sources: list[tuple[str, str]], rel_root: str | None = None,
            recipe: dict | None = None) -> dict:
        recipe = recipes.normalize(recipe or self.book.for_path(rel_root or name))
        self.ledger.update(job_id, recipe=recipe)
        self.ledger.event(job_id, "recipe", f"Using recipe “{recipe['name']}”", {"steps": recipes.describe(recipe)})
        state: JobState = {"job_id": job_id, "name": name, "rel_root": rel_root or name,
                           "sources": [list(s) for s in sources], "job_dir": str(self.s.outbox / job_id),
                           "findings": [], "corrections": [], "agent_facts": [], "recipe": recipe, "outputs": {}}
        return self._invoke(job_id, recipe, state)

    def resume(self, job_id: str, decision: dict) -> dict:
        job = self.ledger.get_job(job_id) or {}
        recipe = recipes.normalize(job.get("recipe") or recipes.TEMPLATES[0])
        return self._invoke(job_id, recipe, Command(resume=decision))

    def _invoke(self, job_id: str, recipe: dict, payload) -> dict:
        config = {"configurable": {"thread_id": job_id}}
        self.ledger.watch(job_id)
        try:
            result = self.graph_for(recipe).invoke(payload, config=config)
        except JobCancelled:
            self.ledger.watch(job_id, False)
            self.ledger.set_status(job_id, "cancelled")
            return {"status": "cancelled"}
        except Exception as exc:
            self.ledger.watch(job_id, False)
            self.ledger.set_status(job_id, "failed", f"{type(exc).__name__}: {exc}"[:300])
            self.ledger.event(job_id, "error", "Processing failed", {"trace": traceback.format_exc()[-1500:]})
            return {"status": "failed", "error": str(exc)}
        self.ledger.watch(job_id, False)
        if "__interrupt__" in result:
            return {"status": "needs_review", "interrupt": result["__interrupt__"][0].value}
        return result

    def pending_review(self, job_id: str) -> dict | None:
        job = self.ledger.get_job(job_id) or {}
        app = self.graph_for(recipes.normalize(job.get("recipe") or recipes.TEMPLATES[0]))
        snap = app.get_state({"configurable": {"thread_id": job_id}})
        for task in snap.tasks or []:
            for intr in task.interrupts or []:
                return intr.value
        return None


def _forecast_summary(state) -> str:
    fcs = state.get("forecasts") or {}
    return " ".join(f"{f['file']}: {f['summary']}" for f in fcs.values())


def _receipt_fields(fx: dict) -> None:
    """A receipt shows the receipt fields (and its trip) for review, not drawing title block fields."""
    if fx.get("doc_type") != "receipt":
        return
    if fx.get("receipt") and not any(f.get("by") in {"agent", "human"} for f in fx["title_block"].values()):
        fx["title_block"] = dict(fx["receipt"])
    if "trip" not in fx["title_block"]:
        _, name = exp.trip_for(fx)
        first = fx["evidence"][0] if fx.get("evidence") else {}
        fx["title_block"]["trip"] = {"value": name, "evidence": first.get("id", ""), "loc": "where it was scanned"}


def _fallback_summary(files: list[dict], findings: list[dict]) -> str:
    parts = []
    for f in files:
        if f.get("doc_type") == "receipt":
            tb = {k: v.get("value") for k, v in f["title_block"].items()}
            who = f" from {tb['merchant']}" if tb.get("merchant") else ""
            amount = f", {tb['total']} {tb.get('currency') or ''}".rstrip() if tb.get("total") else ", total not found"
            when = f" on {tb['date']}" if tb.get("date") else ""
            parts.append(f"Receipt{who}{amount}{when}" + (f", for {tb['trip']}" if tb.get("trip") else ""))
            continue
        label = rules.DOC_TYPES.get(f.get("doc_type"), "file").lower()
        tb = f["title_block"]
        ident = tb.get("drawing_number", tb.get("title", {})).get("value") if tb else None
        article = "an" if label[:1] in "aeiou" else "a"
        parts.append(f"{f['name']} is {article} {label}" + (f" ({ident})" if ident else ""))
    crit = sum(1 for x in findings if x["severity"] == "critical")
    major = sum(1 for x in findings if x["severity"] == "major")
    s = "; ".join(parts) + "."
    if crit or major:
        s += f" Review found {crit} critical and {major} major issue(s)."
    else:
        s += " No major issues found by the rule checks."
    return s


def _register_kb_session(s: Settings, chunks: int) -> None:
    """Make the inbox knowledge base selectable in the existing chat UI."""
    reg = REPO_ROOT / "client" / "kb_data" / "sessions.json"
    if s.indexer_db.parent != reg.parent:
        reg = s.indexer_db.parent / "sessions.json"
    try:
        sessions = json.loads(reg.read_text()) if reg.exists() else []
    except (json.JSONDecodeError, OSError):
        sessions = []
    prev = next((x for x in sessions if x.get("session_id") == s.kb_session), {})
    sessions = [x for x in sessions if x.get("session_id") != s.kb_session]
    sessions.insert(0, {"folder_path": str(s.inbox), "host_path": str(s.inbox), "session_id": s.kb_session,
                        "files_indexed": prev.get("files_indexed", 0) + 1,
                        "total_chunks": prev.get("total_chunks", 0) + chunks,
                        "indexed_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": "Inbox (agent)"})
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps(sessions[:20], indent=2))
