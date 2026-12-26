"""Forecasting harness: data detection, backtests, metrics, hierarchy, drivers, scenarios, safety and the pipeline."""

from __future__ import annotations

import csv
import json
from datetime import datetime

import numpy as np
import pytest

from m2lab.forecast import backends, backtest as bt, data, explain, harness, hierarchy, models, plan as fplan
from m2lab.forecast import samples as fsamples, scenarios as scm


@pytest.fixture(scope="module")
def retail(tmp_path_factory):
    d = tmp_path_factory.mktemp("fc")
    return fsamples.generate(d)


@pytest.fixture(scope="module")
def retail_result(retail, tmp_path_factory):
    out = tmp_path_factory.mktemp("fc-out")
    return harness.run(retail[0], out_dir=out), out


def seasonal(n=96, m=12, seed=0, noise=2.0):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    return 100 + 0.5 * t + 15 * np.sin(2 * np.pi * t / m) + rng.normal(0, noise, n)


# ── data ───────────────────────────────────────────────────────────────────
def test_parsing_dates_and_numbers():
    assert data.parse_date("2024-03") == datetime(2024, 3, 1)
    assert data.parse_date("2024 Q3") == datetime(2024, 7, 1)
    assert data.parse_date("Q2-2025") == datetime(2025, 4, 1)
    assert data.parse_date("31/12/2024") == datetime(2024, 12, 31)
    assert data.parse_date("hello") is None
    assert data.parse_number("$1,234.50") == 1234.5
    assert data.parse_number("(12)") == -12
    assert data.parse_number("12%") == 12
    assert data.parse_number("n/a") is None and data.parse_number("1.2.3") is None


def test_detects_long_layout_and_hierarchy(retail):
    table, schema = data.detect_file(retail[0])
    assert schema.date_column == "month" and schema.frequency == "M" and schema.layout == "long"
    assert set(schema.categories) == {"region", "product"}
    assert {"units", "price", "promo"} <= set(schema.numeric)
    plan = fplan.propose(table, schema, "x.csv")
    assert plan["target"] == "units" and set(plan["drivers"]) == {"price", "promo"}
    assert plan["hierarchy"] == ["region", "product"]  # 3 regions before 3 products: ties keep column order
    assert plan["horizon"] == 12 and plan["windows"] >= 2


def test_detects_excel_weekly(retail):
    _table, schema = data.detect_file(retail[1])
    assert schema.frequency == "W" and schema.date_column == "week_start"


def test_rejects_non_tables_and_symlinks(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4")
    with pytest.raises(data.DataError):
        data.read_tables(p)
    t = tmp_path / "t.csv"
    t.write_text("a,b\n1,2\n")
    link = tmp_path / "l.csv"
    link.symlink_to(t)
    with pytest.raises(data.DataError):
        data.read_tables(link)


def test_missing_period_becomes_gap(retail):
    table, schema = data.detect_file(retail[0])
    panel = data.build_panel(table, schema, "units", ["price"], ["region"])
    i = panel.dates.index(datetime(2020, 7, 1))
    assert np.isnan(panel.total[i]) and len(panel.bottom) == 3


# ── metrics and backtest ───────────────────────────────────────────────────
def test_metrics_known_values():
    actual, fc = np.array([10.0, 20.0]), np.array([12.0, 18.0])
    m = bt.metrics(actual, fc, scale=4.0)
    assert m["mae"] == 2 and m["mase"] == 0.5 and m["bias"] == 0
    assert m["mape"] == pytest.approx(15.0)
    assert bt.mase_scale(np.array([1.0, 2, 3, 4, 5, 6]), 2) == 2.0


def test_backtest_never_sees_the_future():
    y = seasonal()
    seen = []

    def spy(train, h, m, X=None, Xf=None):
        seen.append((len(train), h))
        return np.full(h, train[-1])

    spec = models.ModelSpec("spy", "Spy", "baseline", spy)
    res = bt.run_backtest(y, 12, 12, {"spy": spec}, windows=3)
    assert [s[0] for s in seen] == res["origins"]
    for o in res["origins"]:
        assert o + 12 <= len(y)
    assert res["origins"] == [60, 72, 84]


def test_models_beat_naive_on_seasonal_data():
    y = seasonal()
    res = bt.run_backtest(y, 12, 12, models.available(["naive", "seasonal_naive", "hw_add", "theta", "comb", "regression"]),
                          windows=3)
    best = res["models"][res["ranking"][0]]
    assert best["mase"] < res["models"]["naive"]["mase"]
    assert res["models"]["regression"].get("skipped") == "needs driver columns"


def test_conformal_intervals_cover_roughly_right():
    y = seasonal(n=240, noise=5.0, seed=3)
    res = bt.run_backtest(y, 12, 12, models.available(["hw_add"]), windows=10)
    cov = res["models"]["hw_add"]["coverage_80"]
    assert 60 <= cov <= 97


def test_a_failing_model_does_not_stop_the_comparison():
    def boom(*a, **k):
        raise RuntimeError("bad model")

    specs = {"boom": models.ModelSpec("boom", "Boom", "statistical", boom), **models.available(["naive"])}
    res = bt.run_backtest(seasonal(), 12, 6, specs, windows=2)
    assert "RuntimeError" in res["models"]["boom"]["skipped"] and res["ranking"] == ["naive"]


# ── hierarchy ──────────────────────────────────────────────────────────────
def test_summing_matrix_and_reconciliation_are_coherent():
    keys = [("N", "A"), ("N", "B"), ("S", "A")]
    nodes, S = hierarchy.nodes_from(keys, ["region", "product"])
    assert nodes[0] == () and nodes[-3:] == keys and S.shape == (6, 3)
    rng = np.random.default_rng(0)
    base = rng.normal(10, 3, size=(6, 4))
    for method in ("bottom_up", "ols", "wls_struct"):
        rec = hierarchy.reconcile(base, S, method)
        assert np.allclose(S @ rec[-3:], rec)
    W = hierarchy.shrink_cov(rng.normal(size=(30, 6)))
    rec = hierarchy.reconcile(base, S, "mint_shrink", W)
    assert np.allclose(S @ rec[-3:], rec)


def test_harness_end_to_end(retail_result):
    r, out = retail_result
    assert r["plan"]["target"] == "units"
    best = r["backtest"]["models"][r["best"]]
    assert best["mase"] < r["backtest"]["models"]["seasonal_naive"]["mase"]
    fc = r["forecast"]
    assert len(fc["values"]) == 12 and fc["labels"][0] == "2026-12"
    lo80, hi80 = fc["intervals"]["80"]["low"], fc["intervals"]["80"]["high"]
    lo95, hi95 = fc["intervals"]["95"]["low"], fc["intervals"]["95"]["high"]
    assert all(a <= v <= b for a, v, b in zip(lo80, fc["values"], hi80))
    assert all(a <= c and d <= b for a, b, c, d in zip(lo95, hi95, lo80, hi80))
    h = r["hierarchy"]
    assert h["coherent"] and h["nodes"][0] == "Total" and len(h["nodes"]) == 13
    # the planted anomalies are found
    labels = [a["label"] for a in r["profile"]["anomalies"]]
    assert "2022-04" in labels and "2024-03" in labels
    for k in ("report", "html", "excel", "json", "chart", "models_chart", "scenarios_chart"):
        assert (out / r["outputs"][k]).exists()
    assert "[FC" in (out / "forecast-report.md").read_text()


def test_driver_effects_recover_the_truth(retail_result):
    r, _ = retail_result
    eff = {d["driver"]: d for d in r["drivers"]}
    assert r["effects_model"]["level"] == "panel"
    assert eff["price"]["elasticity"] == pytest.approx(fsamples.TRUTH["elasticity"], abs=0.15)
    assert eff["promo"]["lift_pct"] == pytest.approx(fsamples.TRUTH["promo_lift_pct"], abs=4)
    sc = {s["name"]: s for s in r["scenarios"]}
    assert sc["price +10%"]["difference_pct"] == pytest.approx((1.1 ** -1.2 - 1) * 100, abs=2)
    assert sc["price -10%"]["difference_pct"] > 0


def test_scenario_parsing():
    c = scm.parse_change("price +10% from 2027-03", ["price", "promo"], "units")
    assert c == {"column": "price", "op": "add", "value": 10.0, "pct": True, "from": datetime(2027, 3, 1),
                 "text": "price +10% from 2027-03"}
    assert scm.parse_change("Promo = 1", ["price", "promo"], "units")["op"] == "set"
    assert scm.parse_change("demand -5%", [], "units")["column"] == "units"
    with pytest.raises(scm.ScenarioError):
        scm.parse_change("weather +5%", ["price"], "units")
    s = np.array([10.0, 10, 10])
    d = [datetime(2027, 1, 1), datetime(2027, 2, 1), datetime(2027, 3, 1)]
    assert scm.apply_change(s, d, scm.parse_change("price -50% from 2027-02", ["price"], "u")).tolist() == [10, 5, 5]


# ── explanations ───────────────────────────────────────────────────────────
def test_explanation_cites_only_known_facts(retail_result):
    r, _ = retail_result
    facts = r["facts"]
    ok, _ = explain.validate_rewrite(r["summary"], facts)
    assert ok
    assert not explain.validate_rewrite("Sales will rise 73% next year [FC1].", facts)[0]
    assert not explain.validate_rewrite("Sales look fine [FC999].", facts)[0]
    assert not explain.validate_rewrite("Sales look fine.", facts)[0]


def test_explain_with_model_goes_through_gateway(retail_result, monkeypatch, tmp_path):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from m2lab import llm, policy as pol

    r, _ = retail_result
    good = "Units follow a December peak [FC3]. The chosen model beat the benchmark [FC6]."
    fake = FakeListChatModel(responses=[good, "Units will double by 73% [FC1]."])
    monkeypatch.setattr(llm, "make_model", lambda *a, **k: fake)
    audits = []
    monkeypatch.setattr(pol, "audit", lambda entry, policy, path=None: audits.append(entry))

    class S:
        agent_enabled, provider, model, base_url = True, "openrouter", "some/model", ""

    p = pol.load_policy()
    text, why = explain.explain_with_model(r["facts"], S(), p)
    assert text == good and why == "ok" and audits[-1]["purpose"] == "forecast-explain"
    text, why = explain.explain_with_model(r["facts"], S(), p)
    assert text is None and "number" in why
    p2 = {**p, "mode": "local_only"}
    monkeypatch.setattr(pol, "decide", lambda *a, **k: pol.Decision(False, "blocked for test", "test"))
    text, why = explain.explain_with_model(r["facts"], S(), p2)
    assert text is None and why.startswith("blocked") and audits[-1]["blocked"]


# ── safety ─────────────────────────────────────────────────────────────────
def test_untrusted_names_are_escaped(tmp_path):
    p = tmp_path / "evil.csv"
    rows = [["month", "<script>alert(1)</script>", "=HYPERLINK(\"http://x\")"]]
    for i in range(36):
        rows.append([f"{2023 + i // 12}-{i % 12 + 1:02d}", str(100 + 10 * (i % 12)), str(1 + i % 2)])
    with open(p, "w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    plan, _t, _s = harness.plan_for(p)
    r = harness.run(p, plan, tmp_path / "out")
    html_text = (tmp_path / "out" / "forecast-report.html").read_text()
    svg = (tmp_path / "out" / "forecast.svg").read_text()
    assert "<script>" not in html_text and "<script>" not in svg
    from openpyxl import load_workbook

    wb = load_workbook(tmp_path / "out" / "forecast.xlsx")
    vals = [c.value for row in wb["Facts"].iter_rows() for c in row if isinstance(c.value, str)]
    assert not any(v.startswith("=") for v in vals)
    assert r["plan"]["target"] == "<script>alert(1)</script>"


def test_noncommercial_backends_are_blocked_by_default(monkeypatch):
    monkeypatch.setattr(backends, "_importable", lambda pkg: True)
    monkeypatch.setenv("M2LAB_FORECAST_BACKENDS", "chronos,tabpfn")
    monkeypatch.delenv("M2LAB_ALLOW_NONCOMMERCIAL_MODELS", raising=False)
    st = {b["key"]: b["state"] for b in backends.status()}
    assert st["chronos"] == "on" and st["tabpfn"] == "blocked by licence" and st["timesfm"] == "off"
    assert "fm_chronos" in models.available() and "fm_tabpfn" not in models.available()
    monkeypatch.setenv("M2LAB_ALLOW_NONCOMMERCIAL_MODELS", "1")
    assert "fm_tabpfn" in models.available()
    assert all(b.commercial_ok for b in backends.BACKENDS.values() if b.key != "tabpfn")


def test_foundation_backend_runs_in_the_same_backtest(monkeypatch):
    """A (fake) foundation model is scored like any other model, and a broken one is skipped."""
    monkeypatch.setattr(backends, "_importable", lambda pkg: True)
    monkeypatch.setenv("M2LAB_FORECAST_BACKENDS", "chronos,timesfm")
    monkeypatch.setitem(backends.FORECASTERS, "chronos", models.seasonal_naive)

    def broken(*a, **k):
        raise ImportError("weights not downloaded")

    monkeypatch.setitem(backends.FORECASTERS, "timesfm", broken)
    res = bt.run_backtest(seasonal(), 12, 12, models.available(["naive", "fm_chronos", "fm_timesfm"]), windows=2)
    assert "mase" in res["models"]["fm_chronos"] and "ImportError" in res["models"]["fm_timesfm"]["skipped"]


def test_tabular_features_do_not_leak():
    y = np.arange(30, dtype=float)
    Xtr, ytr, Xte = backends.tabular_features(y, h=5, m=12)
    anchor = Xtr[:, 3]
    assert np.all(anchor == ytr - 12)          # anchor is one season back
    assert np.all(Xte[:, 3] < len(y))          # future rows only use known history
    assert Xte.shape[0] == 5


# ── recipes, pipeline and CLI ──────────────────────────────────────────────
def test_forecast_recipe_order():
    from m2lab import recipes

    r = recipes.normalize({"name": "f", "steps": [{"id": "forecast"}, {"id": "approval"}, {"id": "read"}]})
    ids = [s["id"] for s in r["steps"]]
    assert ids.index("forecast_plan") < ids.index("approval") < ids.index("forecast") < ids.index("export")
    d = recipes.draft_offline("Forecast monthly demand by region with what-if price scenarios")
    assert {"forecast_plan", "approval", "forecast"} <= {s["id"] for s in d["steps"]}
    assert recipes.RecipeBook.__init__ and recipes.normalize(next(t for t in recipes.TEMPLATES if t["id"] == "forecast"))


def test_pipeline_plan_approval_edit_and_forecast(env, retail):
    import shutil

    from m2lab.pipeline import Pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    s.hitl = "auto"
    (s.inbox / "forecast").mkdir(parents=True, exist_ok=True)
    shutil.copy(retail[0], s.inbox / "forecast" / retail[0].name)
    pipe = Pipeline(s)
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    job = inbox.submit(s.inbox / "forecast" / retail[0].name)
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "needs_review" and "Approve the forecast plan" in row["review"]["reasons"]
    intr = pipe.pending_review(job)
    (fid, entry), = intr["forecast_plans"].items()
    assert entry["plan"]["target"] == "units" and entry["steps"][0]["id"] == "profile"
    pipe.resume(job, {"action": "approve", "forecast_plans": {fid: {
        "horizon": 6, "hierarchy": [], "scenarios": [{"name": "Price up", "changes": ["price +5%"]}]}}})
    assert pipe.ledger.get_job(job)["status"] == "done"
    res = json.loads((s.outbox / job / "result.json").read_text())
    fc = res["forecasts"][fid]
    assert fc["horizon"] == 6 and fc["scenarios"][0]["name"] == "Price up"
    assert (s.outbox / job / fc["outputs"]["html"]).exists()
    assert "## Forecasts" in (s.outbox / job / "report.md").read_text()


def test_folder_job_uses_forecast_recipe(env, retail):
    """The watcher submits inbox/forecast/ as one folder job; it must still get the forecast plan."""
    import shutil

    from m2lab.pipeline import Pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    s.hitl = "auto"
    folder = s.inbox / "forecast"
    folder.mkdir(parents=True, exist_ok=True)
    for f in retail:
        shutil.copy(f, folder / f.name)
    pipe = Pipeline(s)
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    assert inbox.top_entry(folder / retail[0].name) == folder
    job = inbox.submit(folder)
    inbox.work_once()
    row = pipe.ledger.get_job(job)
    assert row["status"] == "needs_review" and "Approve the forecast plan" in row["review"]["reasons"]
    assert len(pipe.pending_review(job)["forecast_plans"]) == len(retail)
    pipe.resume(job, {"action": "approve"})
    res = json.loads((s.outbox / job / "result.json").read_text())
    assert pipe.ledger.get_job(job)["status"] == "done" and len(res["forecasts"]) == len(retail)


def test_pipeline_reject_skips_forecast(env, retail):
    import shutil

    from m2lab.pipeline import Pipeline
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    (s.inbox / "forecast").mkdir(parents=True, exist_ok=True)
    shutil.copy(retail[1], s.inbox / "forecast" / retail[1].name)
    pipe = Pipeline(s)
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    job = inbox.submit(s.inbox / "forecast" / retail[1].name)
    inbox.work_once()
    pipe.resume(job, {"action": "reject"})
    assert pipe.ledger.get_job(job)["status"] == "rejected"
    assert not (s.outbox / job / "forecast").exists()


def test_cli_forecast_demo(tmp_path, capsys):
    from m2lab.cli import main

    assert main(["forecast", "--demo", "--out", str(tmp_path / "demo")]) == 0
    out = capsys.readouterr().out
    assert "Backtesting" in out and "Summary" in out
    assert (tmp_path / "demo" / "report" / "forecast-report.html").exists()


def test_chart_data_is_compact_and_finite(retail_result):
    from m2lab.forecast import charts

    r, _ = retail_result
    d = charts.chart_data(r, max_hist=60)
    json.dumps(d, allow_nan=False)                       # no NaN or Infinity reaches the browser
    assert len(d["history"]["values"]) == 60 and len(d["history"]["labels"]) == 60
    h = len(d["forecast"]["values"])
    for band in d["forecast"]["bands"].values():
        assert len(band["low"]) == h and all(lo <= hi for lo, hi in zip(band["low"], band["high"]))
    assert [m["label"] for m in d["models"]][0] == r["backtest"]["models"][r["best"]]["label"]
    total = d["nodes"][0]
    assert total["name"] == "Total" and len(total["history"]) == 60 and len(total["forecast"]) == h
    assert all(a["label"] in d["history"]["labels"] for a in d["anomalies"])
