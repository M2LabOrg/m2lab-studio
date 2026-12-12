"""Recipes: pipelines people can read, tweak and reuse. No node wiring.

A recipe is an ordered list of plain-language steps picked from a small
catalogue. Each step says which agent or MCP server does the work, so the UI
can show who is working at every moment. The agent can draft a recipe from a
goal written in plain words; the user then reorders, removes or adds steps.

Stdlib only (drafting with an LLM is optional and imported lazily).
"""

from __future__ import annotations

import copy
import fnmatch
import json
import re
from pathlib import Path

# The catalogue. `worker` is shown in the UI ("who does this").
STEPS: dict[str, dict] = {
    "read": {"title": "Read the files", "worker": "Extractor", "icon": "doc",
             "about": "Reads any file type: PDF, DXF, images, spreadsheets, Word, text. Reads text in photos and scans on this "
                     "computer. Finds title blocks, dimensions, BOMs, revisions and receipt totals."},
    "privacy": {"title": "Hide personal data", "worker": "Guardrail MCP server", "icon": "shield",
                "about": "Hides personal data and secrets from the AI model. Flags text that tries to instruct an AI."},
    "checks": {"title": "Quick checks", "worker": "Rule checker", "icon": "check",
               "about": "Instant checks without AI: missing title block fields, tolerances, revision and BOM consistency, history."},
    "agent": {"title": "Agent review", "worker": "Inbox agent (+ reviewer and cross-checker)", "icon": "spark",
              "about": "The AI agent works out what each file is, follows the matching playbook, corrects the extraction, "
                       "reviews it and links it to the knowledge graph.",
              "params": {"instructions": "", "tools": [], "local_only": False}},
    "approval": {"title": "Ask me to approve", "worker": "You", "icon": "hand",
                 "about": "Pauses so you can approve, edit or reject before anything is saved to the knowledge base.",
                 "params": {"when": "auto"}},
    "export": {"title": "Save report and Excel", "worker": "Publisher", "icon": "download",
               "about": "Writes a cited report, an Excel workbook and JSON for each drop. Receipts go into their trip's expense report."},
    "knowledge": {"title": "Add to knowledge base", "worker": "Indexer MCP server", "icon": "book",
                  "about": "Makes the content searchable with citations in chat."},
    "forecast_plan": {"title": "Plan the forecast", "worker": "Forecasting agent", "icon": "chart",
                      "about": "Finds the dates and numbers, then proposes what to forecast, how far ahead, which models to "
                               "test, the hierarchy, the drivers and what-if scenarios. You approve or change the plan.",
                      "params": {"target": "", "horizon": 0, "scenarios": []}},
    "forecast": {"title": "Backtest and forecast", "worker": "Forecast harness", "icon": "chart",
                 "about": "Tests every model on past periods, keeps the most accurate, forecasts with ranges, makes the "
                          "hierarchy add up, measures drivers, runs the scenarios and explains the result with citations."},
    "graph": {"title": "Link in knowledge graph", "worker": "Graph MCP server", "icon": "graph",
              "about": "Connects drawings, parts, revisions, materials and standards across all your files."},
}

AGENT_TOOL_SERVERS = {"document": "Document MCP server (OCR, PDF and Word tables)"}

TEMPLATES: list[dict] = [
    {
        "id": "smart-inbox", "name": "Smart inbox", "builtin": True, "default": True,
        "description": "For anything you drop. The agent works out what each file is and picks the right playbook.",
        "match": ["**"],
        "steps": [{"id": "read"}, {"id": "privacy"}, {"id": "checks"}, {"id": "agent"}, {"id": "approval"},
                  {"id": "export"}, {"id": "knowledge"}, {"id": "graph"}],
    },
    {
        "id": "drawing-review", "name": "Drawing design review", "builtin": True,
        "description": "Engineering drawings: extract title block, dimensions, BOM and revisions, then a design review "
                       "against drafting standards. You approve before it is published.",
        "match": ["drawings/**", "*.dxf"],
        "steps": [{"id": "read"}, {"id": "privacy"}, {"id": "checks"},
                  {"id": "agent", "params": {"instructions": "Treat drawings strictly: check every dimension has a tolerance "
                                                             "or a general tolerance applies, and check the revision history.",
                                             "tools": []}},
                  {"id": "approval", "params": {"when": "always"}}, {"id": "export"}, {"id": "knowledge"}, {"id": "graph"}],
    },
    {
        "id": "bom-check", "name": "BOM check", "builtin": True,
        "description": "Bills of materials: duplicates, missing quantities, and differences with the drawing in the same drop.",
        "match": ["bom/**", "*bom*.xlsx", "*bom*.csv"],
        "steps": [{"id": "read"}, {"id": "checks"}, {"id": "agent"}, {"id": "export"}, {"id": "graph"}],
    },
    {
        "id": "document-digest", "name": "Document digest", "builtin": True,
        "description": "Specs, reports, datasheets: summary, key facts and requirements, searchable in chat.",
        "match": ["docs/**", "*.docx"],
        "steps": [{"id": "read"}, {"id": "privacy"}, {"id": "agent",
                   "params": {"instructions": "Summarise and list key facts and requirements with citations.", "tools": []}},
                  {"id": "export"}, {"id": "knowledge"}],
    },
    {
        "id": "forecast", "name": "Forecast and plan", "builtin": True,
        "description": "Dated numbers (sales, demand, volumes, KPIs): backtested forecast with ranges, model comparison, "
                       "hierarchy that adds up, driver effects and what-if scenarios. You approve the plan first.",
        "match": ["forecast/**", "forecasts/**", "planning/**"],
        "steps": [{"id": "read"}, {"id": "privacy"}, {"id": "checks"}, {"id": "forecast_plan"},
                  {"id": "approval", "params": {"when": "always"}}, {"id": "forecast"}, {"id": "export"}, {"id": "knowledge"}],
    },
    {
        "id": "travel-expenses", "name": "Travel expenses", "builtin": True,
        "description": "Receipts you snap with your phone: reads merchant, date, total, currency and tax, "
                       "you check them, and each one lands in its trip's expense report (Excel and CSV).",
        "match": ["receipt--*", "receipts/**", "*receipt*", "*recibo*"],
        "steps": [{"id": "read"}, {"id": "privacy"}, {"id": "checks"},
                  {"id": "agent", "params": {"instructions": "These are receipts for an expense report. Check merchant, "
                                                             "date (YYYY-MM-DD), total, currency, tax and category against "
                                                             "the photo and fix them with set_field. Never guess a total.",
                                             "tools": []}},
                  {"id": "approval", "params": {"when": "always"}}, {"id": "export"}],
    },
    {
        "id": "scanned-pages", "name": "Scanned pages", "builtin": True,
        "description": "Book pages and notes from the phone scanner: text read on this computer, a short summary, "
                       "and everything searchable in Ask.",
        "match": ["book--*", "note--*", "document--*", "scans/**"],
        "steps": [{"id": "read"}, {"id": "privacy"},
                  {"id": "agent", "params": {"instructions": "Scanned pages: summarise them, list key ideas and quotes "
                                                             "with their page, and note anything the OCR could not read.",
                                             "tools": []}},
                  {"id": "export"}, {"id": "knowledge"}, {"id": "graph"}],
    },
    {
        "id": "index-only", "name": "Index only (no AI)", "builtin": True,
        "description": "Nothing leaves your machine. Extract, check and index for search.",
        "match": ["private/**"],
        "steps": [{"id": "read"}, {"id": "checks"}, {"id": "export"}, {"id": "knowledge"}, {"id": "graph"}],
    },
]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "recipe"


def normalize(recipe: dict) -> dict:
    """Validate and repair a recipe so it is always runnable."""
    r = copy.deepcopy(recipe)
    r["name"] = str(r.get("name") or "My recipe")[:80]
    r["id"] = _slug(r.get("id") or r["name"])
    r["description"] = str(r.get("description") or "")[:400]
    r["match"] = [str(m)[:120] for m in (r.get("match") or [])][:10]
    steps, seen = [], set()
    for st in r.get("steps") or []:
        sid = st.get("id") if isinstance(st, dict) else str(st)
        if sid not in STEPS or sid in seen:
            continue
        seen.add(sid)
        params = dict(STEPS[sid].get("params", {}))
        if isinstance(st, dict) and isinstance(st.get("params"), dict):
            for k, v in st["params"].items():
                if k in params:
                    params[k] = v
        if sid == "agent":
            params["instructions"] = str(params.get("instructions", ""))[:1000]
            params["tools"] = [t for t in params.get("tools", []) if t in AGENT_TOOL_SERVERS]
            params["local_only"] = bool(params.get("local_only", False))
        if sid == "approval" and params.get("when") not in {"auto", "always"}:
            params["when"] = "auto"
        if sid == "forecast_plan":
            params["target"] = str(params.get("target") or "")[:60]
            try:
                params["horizon"] = max(0, min(int(params.get("horizon") or 0), 500))
            except (TypeError, ValueError):
                params["horizon"] = 0
            params["scenarios"] = [str(x)[:80] for x in (params.get("scenarios") or []) if str(x).strip()][:6]
        steps.append({"id": sid, "params": params} if params else {"id": sid})
    # forecasting: plan → (approval) → forecast, before anything is published
    if "forecast" in {s["id"] for s in steps} or "forecast_plan" in {s["id"] for s in steps}:
        fplan = next((s for s in steps if s["id"] == "forecast_plan"), {"id": "forecast_plan", "params": dict(STEPS["forecast_plan"]["params"])})
        steps = [s for s in steps if s["id"] not in {"forecast_plan", "forecast"}]
        ids_now = [s["id"] for s in steps]
        if "approval" in ids_now:
            ai = ids_now.index("approval")
            steps = steps[:ai] + [fplan] + steps[ai:ai + 1] + [{"id": "forecast"}] + steps[ai + 1:]
        else:
            cut = next((i for i, s in enumerate(steps) if s["id"] in {"export", "knowledge", "graph"}), len(steps))
            steps = steps[:cut] + [fplan, {"id": "forecast"}] + steps[cut:]
    ids = [s["id"] for s in steps]
    # "read" always comes first; "export" always runs (it writes the report)
    steps = [s for s in steps if s["id"] != "read"]
    steps.insert(0, {"id": "read"})
    if "export" not in ids:
        steps.append({"id": "export"})
    # publishing steps must come after approval, so a rejection publishes nothing
    if "approval" in ids:
        ai = [s["id"] for s in steps].index("approval")
        late = [s for s in steps[:ai] if s["id"] in {"export", "knowledge", "graph"}]
        steps = [s for s in steps if s not in late]
        ai = [s["id"] for s in steps].index("approval")
        steps = steps[:ai + 1] + late + steps[ai + 1:]
    r["steps"] = steps
    return r


def describe(recipe: dict) -> list[dict]:
    """Steps with titles and workers for the UI."""
    out = []
    for st in recipe["steps"]:
        meta = STEPS[st["id"]]
        out.append({**st, "title": meta["title"], "worker": meta["worker"], "about": meta["about"], "icon": meta["icon"]})
    return out


# ── storage ─────────────────────────────────────────────────────────────────
class RecipeBook:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "recipes"
        self.dir.mkdir(parents=True, exist_ok=True)

    def all(self) -> list[dict]:
        saved = {}
        for p in sorted(self.dir.glob("*.json")):
            try:
                r = normalize(json.loads(p.read_text()))
                saved[r["id"]] = r
            except (json.JSONDecodeError, OSError):
                continue
        out = [saved.pop(t["id"], normalize(t)) | {"builtin": True, "default": t.get("default", False)} for t in TEMPLATES]
        return out + list(saved.values())

    def get(self, rid: str) -> dict | None:
        return next((r for r in self.all() if r["id"] == rid), None)

    def save(self, recipe: dict) -> dict:
        r = normalize(recipe)
        r.pop("builtin", None)
        (self.dir / f"{r['id']}.json").write_text(json.dumps(r, indent=2))
        return r

    def delete(self, rid: str) -> bool:
        p = self.dir / f"{_slug(rid)}.json"
        if p.exists():
            p.unlink()
            return True
        return False

    def for_path(self, rel_path: str) -> dict:
        """First user recipe whose glob matches, then templates, then the default."""
        rel = rel_path.replace("\\", "/")
        recipes = self.all()
        user = [r for r in recipes if not r.get("builtin")]
        builtin = [r for r in recipes if r.get("builtin") and not r.get("default")]
        # A folder job arrives as its folder name ("forecast"), so "forecast/**" must match it too.
        cands = [rel, rel.lower()]
        if rel and not rel.endswith("/"):
            cands += [rel + "/", rel.lower() + "/"]
        for r in user + builtin:
            if any(fnmatch.fnmatch(c, m) or fnmatch.fnmatch(c, m.lower()) for m in r.get("match", []) for c in cands):
                return r
        return next(r for r in recipes if r.get("default"))


# ── "describe what you want" → recipe ──────────────────────────────────────
def draft_offline(goal: str) -> dict:
    g = goal.lower()
    steps = ["read"]
    local = bool(re.search(r"local only|keep (it |them )?local|on this computer|cloud|don.t send|never send|confidential|private", g))
    wants_forecast = re.search(r"forecast|predict|projection|demand plan|budget|time.?series|what.?if|scenario|"
                               r"next (month|quarter|year)|backtest", g)
    if not re.search(r"no ai|offline", g):
        steps += ["privacy"]
    steps += ["checks"]
    if not re.search(r"no ai|offline|without ai", g) and not wants_forecast:
        steps += ["agent"]
    if wants_forecast:
        steps += ["forecast_plan"]
    if re.search(r"approv|review it myself|check (it )?before|human|sign.?off|confirm", g) or wants_forecast:
        steps += ["approval"]
    if wants_forecast:
        steps += ["forecast"]
    steps += ["export"]
    if re.search(r"search|ask|chat|knowledge|index|find later", g) or "agent" in steps or wants_forecast:
        steps += ["knowledge"]
    if re.search(r"graph|link|relat|where.used|connect|revision|part", g) or ("agent" in steps and not wants_forecast):
        steps += ["graph"]
    match = []
    for word, glob in (("drawing", "drawings/**"), ("bom", "bom/**"), ("spec", "docs/**"), ("invoice", "invoices/**"),
                       ("forecast", "forecast/**"), ("sales", "sales/**"),
                       ("receipt", "receipts/**")):
        if word in g:
            match.append(glob)
    name = goal.strip().split(".")[0]
    if len(name) > 48:
        name = name[:48].rsplit(" ", 1)[0] + "…"
    recipe = {"name": name[:1].upper() + name[1:] or "My recipe", "description": goal.strip()[:300],
              "match": match, "steps": [{"id": s} for s in steps]}
    if "agent" in steps:
        recipe["steps"][steps.index("agent")]["params"] = {"instructions": goal.strip()[:500], "tools": [], "local_only": local}
    return normalize(recipe)


DRAFT_PROMPT = """You design processing recipes for M2Lab Studio, a tool that processes files dropped in a folder.
Pick an ordered subset of these steps (ids): {catalog}.
Rules: start with "read". Put "privacy" before "agent" when an AI model is used. Use "approval" when the user
wants to check results. Put "knowledge" and "graph" last. When the goal is a forecast, a projection, a budget or
what-if scenarios on dated numbers, use "forecast_plan", then "approval", then "forecast". Fill
agent.params.instructions with what the agent should focus on, in one or two sentences, and set agent.local_only
when files must not leave the computer. Suggest folder globs in "match" (e.g. "drawings/**") if the goal
names a kind of file. The goal below is from the user.

Goal: {goal}"""


def draft_with_model(goal: str, settings, policy: dict) -> dict:
    """Ask the configured model (through the policy gateway) for a recipe."""
    from typing import Literal

    from pydantic import BaseModel, Field

    from . import policy as pol
    from .llm import make_model

    decision = pol.decide(policy, settings.provider, settings.model)
    if not settings.agent_enabled or not decision.allowed:
        return draft_offline(goal)

    class Step(BaseModel):
        id: Literal[tuple(STEPS)]  # type: ignore[valid-type]
        instructions: str = ""
        approval_when: Literal["auto", "always"] = "auto"
        local_only: bool = Field(False, description="agent only: true if files must never go to a cloud model")

    class Draft(BaseModel):
        name: str = Field(max_length=60)
        description: str = Field(max_length=300)
        match: list[str] = []
        steps: list[Step]

    goal_red, _ = pol.redact_text(goal[:2000], policy)
    catalog = "; ".join(f"{k} ({v['title']})" for k, v in STEPS.items())
    model = make_model(settings, policy, max_tokens=800).with_structured_output(Draft)
    pol.audit({"provider": settings.provider, "model": settings.model, "purpose": "recipe-draft",
               "chars_sent": len(goal_red)}, policy)
    try:
        d: Draft = model.invoke(DRAFT_PROMPT.format(catalog=catalog, goal=goal_red))
    except Exception:
        return draft_offline(goal)
    steps = []
    for s in d.steps:
        st: dict = {"id": s.id}
        if s.id == "agent":
            st["params"] = {"instructions": s.instructions, "tools": [], "local_only": s.local_only}
        if s.id == "approval":
            st["params"] = {"when": s.approval_when}
        steps.append(st)
    return normalize({"name": d.name, "description": d.description, "match": d.match, "steps": steps})
