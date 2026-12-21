"""Build dashboard, the free first step: inventory, relatedness and price check. No model is ever called."""

import json

from m2lab import dashboard as dsh
from tests.test_eyes import H, openrouter, web  # noqa: F401  (fixtures)


def _drawing(name, number, title, parts, materials=()):
    return {"name": name, "kind": "pdf", "doc_type": "engineering_drawing", "page_count": 1,
            "title_block": {"drawing_number": {"value": number}, "title": {"value": title}},
            "entities": {"part_numbers": list(parts), "materials": list(materials), "standards": ["ISO 2768-m"]},
            "evidence": [{"id": "F1:T1", "kind": "text", "text": f"{number} {title} " * 20}]}


def _bom():
    return {"name": "AC-2000_purchasing-BOM.xlsx", "kind": "spreadsheet", "doc_type": "bill_of_materials",
            "entities": {"part_numbers": ["AC-2001", "AC-1042", "AC-1050"], "materials": ["S355JR"]},
            "bom": [{"part_number": "AC-1042", "qty": 4}],
            "tables": [{"name": "BOM", "columns": ["Item", "Part No", "Qty"], "rows": [["1", "AC-1042", "4"]], "row_count": 5}],
            "evidence": [{"id": "F1:T1", "kind": "text", "text": "Item | Part No | Qty\n1 | AC-1042 | 4"}]}


def _series(name="energy-demand_weekly.xlsx", weeks=60):
    rows = [[_week(i), str(1000 + 3 * i)] for i in range(weeks)]
    return {"name": name, "kind": "spreadsheet", "doc_type": "time_series", "entities": {},
            "tables": [{"name": "Weekly energy", "columns": ["week_start", "energy_kwh"], "rows": rows, "row_count": weeks}],
            "evidence": [{"id": "F1:T1", "kind": "text", "text": "week_start | energy_kwh"}]}


def _week(i):
    from datetime import date, timedelta

    return (date(2023, 1, 2) + timedelta(weeks=i)).isoformat()


def _project(web, env, name, files, status="done"):  # noqa: F811
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings

    s = load_settings()
    proj = web.post("/api/studio/projects", headers=H, json={"name": name}).get_json()
    led = Ledger(s.ledger_db)
    for i, fx in enumerate(files):
        jid = f"j-{proj['id']}-{i}"
        led.create_job(jid, str(s.inbox / proj["folder"] / fx["name"]), fx["name"], "fp-" + jid)
        led.set_status(jid, status)
        (s.outbox / jid).mkdir(parents=True, exist_ok=True)
        (s.outbox / jid / "result.json").write_text(json.dumps({"job_id": jid, "status": status, "files": [fx]}))
    return proj


def test_files_that_share_part_numbers_belong_together_and_a_series_is_found(web, env):  # noqa: F811
    proj = _project(web, env, "Pump", [
        _drawing("AC-2000_pump-assembly.pdf", "AC-2000", "CENTRIFUGAL PUMP ASSEMBLY", ["AC-2001", "AC-1042", "AC-1050"]),
        _drawing("AC-1042_mounting-bracket.pdf", "AC-1042", "MOUNTING BRACKET", ["AC-1042"], ["S355JR"]),
        _bom(), _series()])
    r = web.get(f"/api/studio/projects/{proj['id']}/dashboard").get_json()
    assert r["free"] and not r["paid_steps_available"]
    assert len(r["files"]) == 4 and "_keys" not in r["files"][0]
    rel = r["related"]
    assert rel["verdict"] == "mostly"  # the energy sheet shares nothing with the pump files
    assert rel["groups"][0]["label"] == "Centrifugal pump assembly" and len(rel["groups"][0]["files"]) == 3
    assert "They share part numbers AC-1042" in rel["summary"]
    assert [s["file"] for s in r["series"]] == ["energy-demand_weekly.xlsx"] and r["series"][0]["frequency"] == "weekly"
    assert "time series found" in r["summary"] and "seriess" not in r["summary"]


def test_unrelated_files_are_said_to_be_separate(web, env):  # noqa: F811
    proj = _project(web, env, "Mixed", [
        _drawing("AC-1042_mounting-bracket.pdf", "AC-1042", "MOUNTING BRACKET", ["AC-1042"]),
        _series(),
        {"name": "receipt.jpg", "kind": "image", "doc_type": "receipt", "entities": {}, "evidence": []}])
    rel = web.get(f"/api/studio/projects/{proj['id']}/dashboard").get_json()["related"]
    assert rel["verdict"] == "separate" and len(rel["groups"]) == 3
    assert "separate stories" in rel["summary"]


def test_a_common_drawing_standard_alone_does_not_join_files():
    a = {"name": "a.pdf", "kind": "pdf", "_keys": dsh._keys({"entities": {"standards": ["ISO 2768-m", "ISO 128"]}})}
    b = {"name": "b.pdf", "kind": "pdf", "_keys": dsh._keys({"entities": {"standards": ["ISO 2768-m", "ISO 128"]}})}
    assert dsh.relatedness([a, b])["verdict"] == "separate"


def test_price_check_uses_your_own_models_and_caps_the_preview(web, env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("M2LAB_VISION_MODEL", "deepseek/deepseek-v4.1-flash")
    big = {"name": "spec.docx", "kind": "word", "doc_type": "technical_document", "entities": {"part_numbers": ["AC-1042"]},
           "evidence": [{"id": "F1:T1", "kind": "text", "text": "x" * 200_000}]}
    proj = _project(web, env, "Priced", [big, _drawing("AC-1042.pdf", "AC-1042", "BRACKET", ["AC-1042"])])
    p = web.get(f"/api/studio/projects/{proj['id']}/dashboard").get_json()["price"]
    assert p["can"] and p["model"] == "deepseek/deepseek-v4-pro"
    assert 0 < p["preview_usd"] <= p["full_usd"] * dsh.PREVIEW_SHARE + 1e-9 and p["preview_usd"] <= dsh.PREVIEW_MAX_USD
    assert p["tokens"]["eyes_in"] == dsh.DRAWING_IN  # the drawing is priced with the eyes model, one page
    # a long file is read only up to the cap
    assert p["tokens"]["main_in"] < dsh.MAX_CHARS / dsh.CHARS_PER_TOKEN + 20_000


def test_the_cap_decides_what_would_be_offered(web, env):  # noqa: F811
    from m2lab import policy as pol

    p = pol.load_policy()
    p["limits"]["monthly_budget_usd"] = 0.000001
    pol.save_policy(p)
    proj = _project(web, env, "Capped", [_bom(), _drawing("AC-1042.pdf", "AC-1042", "BRACKET", ["AC-1042"])])
    sp = web.get(f"/api/studio/projects/{proj['id']}/dashboard").get_json()["spend"]
    assert sp["cap"] and not sp["fits_full"]


def test_no_model_connected_still_checks_for_free(env, tmp_path):
    from m2lab.settings import load_settings

    s = load_settings()
    assert not s.agent_enabled
    files = [{"name": "a.pdf", "kind": "pdf", "chars": 10, "pages": 1, "series": [], "_keys": {}}]
    p = dsh.price(s, files)
    assert not p["can"] and "Settings" in p["reason"]


def test_files_still_being_read_are_not_counted(web, env):  # noqa: F811
    proj = _project(web, env, "Busy", [_bom()], status="extracting")
    r = web.get(f"/api/studio/projects/{proj['id']}/dashboard").get_json()
    assert r["files"] == [] and r["waiting"][0]["status"] == "reading"
    assert "Wait until" in r["ready"]


def test_unknown_project_is_404(web):  # noqa: F811
    assert web.get("/api/studio/projects/nope/dashboard").status_code == 404


def test_the_check_never_calls_a_model(web, env, monkeypatch):  # noqa: F811
    from m2lab import llm

    def boom(*a, **k):
        raise AssertionError("the free check must not call a model")

    for name in ("make_model", "make_fallback_models", "gated_invoke"):
        monkeypatch.setattr(llm, name, boom)
    proj = _project(web, env, "Quiet", [_bom(), _series()])
    assert web.get(f"/api/studio/projects/{proj['id']}/dashboard").status_code == 200


def test_project_page_has_the_button():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "client" / "static" / "studio" / "studio.js").read_text()
    assert 'id="pj-dash"' in js and "/dashboard`" in js and "dashboardCheck(pr)" in js
    assert "not switched on yet" in js  # honest: the paid steps are not offered until they exist
