"""Phone scanner: page cleanup, OCR, the travel expenses recipe and its API (needs the `scan` extra)."""

from __future__ import annotations

import io
import json
import sys
from datetime import date
from pathlib import Path

import pytest

# ── page cleanup and OCR (need the `scan` extra) ─────────────────────────────
cv2 = pytest.importorskip("cv2")


def _photo(n=0) -> bytes:
    from m2lab.samples import SAMPLE_RECEIPTS, make_receipt_photo

    buf = io.BytesIO()
    make_receipt_photo(SAMPLE_RECEIPTS[n]["lines"], seed=n).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def test_clean_page_finds_and_flattens_the_receipt():
    from PIL import Image

    from m2lab import scan

    raw = Image.open(io.BytesIO(_photo(1)))
    im, info = scan.clean_page(_photo(1))
    assert info.cropped and info.enhanced
    assert im.width * im.height < 0.5 * raw.width * raw.height  # the table is gone
    assert not im.getexif()  # no camera metadata (GPS) is written


def test_exif_and_gps_are_dropped_and_rotation_applied():
    from PIL import Image

    from m2lab import scan

    src = Image.new("RGB", (400, 200), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 on display
    exif[0x8825] = {1: "N", 2: (51.0, 30.0, 0.0)}
    buf = io.BytesIO()
    src.save(buf, "JPEG", exif=exif)
    im = scan.safe_reencode(buf.getvalue())
    assert im.size == (200, 400)
    out = Image.open(io.BytesIO(scan.to_jpeg(im)))
    assert not out.getexif()


def test_not_an_image_is_refused():
    from m2lab import scan

    with pytest.raises(Exception):
        scan.clean_page(b"%PDF-1.7 not a photo")


ocr = pytest.importorskip("rapidocr")


def test_receipts_flow_into_a_trip_expense_report(env):
    from m2lab.expenses import Expenses
    from m2lab.pipeline import Pipeline
    from m2lab.samples import generate_receipts
    from m2lab.settings import load_settings
    from m2lab.watcher import Inbox

    s = load_settings()
    pipe = Pipeline(s)
    inbox = Inbox(s, lambda: pipe, ledger=pipe.ledger)
    made = generate_receipts(s.inbox)
    jobs = [inbox.submit(p) for p in made]
    while inbox.work_once(timeout=0.1):
        pass
    # the travel expenses recipe always asks a person first
    for j in jobs:
        row = pipe.ledger.get_job(j)
        assert row["status"] == "needs_review", row["status_detail"]
        assert row["recipe"]["id"] == "travel-expenses"
    review = pipe.pending_review(jobs[1])
    f = review["files"][0]
    assert f["doc_type"] == "receipt"
    assert f["title_block"]["total"] == "300.00" and f["title_block"]["merchant"] == "HOTEL MIRADOURO"
    assert f["title_block"]["trip"] == "Lisbon trip"
    pending = json.loads((s.outbox / jobs[1] / "pending.json").read_text())
    assert pending["files"][0]["title_block"]["total"].get("box"), "the total has a box on the photo"
    # nothing is in the expense report before review
    assert Expenses(s.expenses_db).trips() == []
    # approve two (one with a correction), reject the third
    pipe.ledger.put_decision(jobs[0], {"action": "approve", "edits": [
        {"file_id": "F1", "title_block": {"total": "11.20", "category": "Meals"}}]})
    pipe.ledger.put_decision(jobs[1], {"action": "approve"})
    pipe.ledger.put_decision(jobs[2], {"action": "reject"})
    inbox.poll_decisions()
    while inbox.work_once(timeout=0.1):
        pass
    t = Expenses(s.expenses_db).trip("lisbon-trip")
    assert t["count"] == 2 and t["totals"] == {"EUR": 311.2} and t["unreviewed"] == 0
    assert {i["category"] for i in t["items"]} == {"Meals", "Lodging"}
    folder = s.outbox / "expenses" / "lisbon-trip"
    assert (folder / "expense-report.xlsx").exists() and "311.20" in (folder / "expense-report.md").read_text()
    res = json.loads((s.outbox / jobs[1] / "result.json").read_text())
    assert res["outputs"]["expenses"] == ["lisbon-trip"]
    assert res["summary"].startswith("Receipt from HOTEL MIRADOURO, 300.00 EUR")

    # the same receipt scanned again (another photo) is flagged as a duplicate
    import shutil

    shutil.copy(made[1], s.inbox / "receipt--lisbon-trip--again.jpg")
    from PIL import Image

    im = Image.open(s.inbox / "receipt--lisbon-trip--again.jpg")
    im.rotate(0.5, expand=False, fillcolor="white").save(s.inbox / "receipt--lisbon-trip--again.jpg")
    j = inbox.submit(s.inbox / "receipt--lisbon-trip--again.jpg")
    inbox.work_once()
    titles = [x["title"] for x in pipe.pending_review(j)["findings"]]
    assert "This looks like a receipt you already added" in titles


def test_rates_convert_to_a_home_currency(env):
    from m2lab.expenses import Expenses
    from m2lab.settings import load_settings

    s = load_settings()
    ex = Expenses(s.expenses_db)

    def fx(sha, total, cur, d):
        return {"file_id": "F1", "name": f"{sha}.jpg", "sha256": sha, "scan": {"group": "oslo"},
                "title_block": {"total": {"value": total}, "currency": {"value": cur}, "date": {"value": d},
                                "merchant": {"value": "=HYPERLINK(\"x\")"}}}

    ex.record(fx("a", "390,00", "NOK", "2026-03-02"), "j1", True)
    ex.record(fx("b", "12.00", "EUR", "2026-03-03"), "j2", False)
    t = ex.trip("oslo")
    assert t["home_total"] is None and t["unreviewed"] == 1
    t = ex.set_trip("oslo", home_currency="EUR", rates={"NOK": 0.085, "euros": 1, "SEK": -2})
    assert t["home_total"] == round(390 * 0.085 + 12, 2) and t["rates"] == {"NOK": 0.085}
    ex.write_reports("oslo", s.outbox)
    csv_text = (s.outbox / "expenses" / "oslo" / "expenses.csv").read_text()
    assert "'=HYPERLINK" in csv_text  # a value from a photo never becomes a spreadsheet formula


# ── web API ─────────────────────────────────────────────────────────────────
flask = pytest.importorskip("flask")
CLIENT = Path(__file__).resolve().parents[2] / "client"
H = {"X-M2Lab": "1"}


@pytest.fixture()
def web(env, monkeypatch):
    monkeypatch.setenv("M2LAB_EMBEDDED_WATCHER", "0")
    sys.path.insert(0, str(CLIENT))
    import studio_routes

    app = flask.Flask(__name__, template_folder=str(CLIENT / "templates"), static_folder=str(CLIENT / "static"))
    app.register_blueprint(studio_routes.bp)
    app.testing = True
    return app.test_client()


def test_scan_api_cleans_and_files_receipts(web, env):
    from PIL import Image

    r = web.post("/api/studio/scan/clean", headers=H, data={"photo": (io.BytesIO(_photo(0)), "IMG_1.jpg")},
                 content_type="multipart/form-data")
    assert r.status_code == 200 and r.headers["Content-Type"] == "image/jpeg"
    assert json.loads(r.headers["X-Scan-Info"])["cropped"] is True
    cleaned = r.data
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "receipt", "trip": "Lisbon, December", "cleaned": "1",
                       "pages": [(io.BytesIO(cleaned), "p1.jpg"), (io.BytesIO(_photo(2)), "p2.jpg")]})
    body = r.get_json()
    assert r.status_code == 200 and len(body["saved"]) == 2
    assert all(n.startswith("receipt--lisbon-december--") for n in body["saved"])
    assert Image.open(env / "inbox" / body["saved"][0]).format == "JPEG"
    st = web.get("/api/studio/state").get_json()["scan"]
    assert st["ocr"] is True


def test_scan_api_makes_one_pdf_for_book_pages(web, env):
    pages = [(io.BytesIO(_photo(i)), f"p{i}.jpg") for i in range(3)]
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "book", "title": "../../etc/Thinking in Systems", "pages": pages})
    saved = r.get_json()["saved"]
    assert len(saved) == 1 and saved[0].startswith("book--etc-thinking-in-systems--") and saved[0].endswith(".pdf")
    assert (env / "inbox" / saved[0]).read_bytes()[:4] == b"%PDF"


def test_scan_api_refuses_bad_input(web):
    assert web.post("/api/studio/scan/clean", data={}).status_code == 403  # CSRF header
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "evil", "pages": [(io.BytesIO(b"x"), "a.jpg")]})
    assert r.status_code == 400
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "receipt", "pages": [(io.BytesIO(b"<svg onload=alert(1)>"), "a.jpg")]})
    assert r.status_code == 400
    assert web.get("/api/studio/expenses/..%2Fx").status_code == 404
    assert web.get("/api/studio/expenses/x/download/..%2F..%2Fsettings.json").status_code == 404
    assert web.get("/api/studio/scan/sample-photos/0").headers["Content-Type"] == "image/jpeg"


def test_expenses_api(web, env):
    from m2lab.expenses import Expenses
    from m2lab.settings import load_settings

    ex = Expenses(load_settings().expenses_db)
    ex.record({"file_id": "F1", "name": "a.jpg", "sha256": "a", "scan": {"group": "lisbon-trip"},
               "title_block": {"total": {"value": "10.00"}, "currency": {"value": "EUR"},
                               "date": {"value": str(date.today())}}}, "job-1", False)
    trips = web.get("/api/studio/expenses").get_json()["trips"]
    assert trips[0]["slug"] == "lisbon-trip" and trips[0]["totals"] == {"EUR": 10.0}
    item = web.get("/api/studio/expenses/lisbon-trip").get_json()["items"][0]
    r = web.post(f"/api/studio/expenses/items/{item['id']}", headers=H, json={"category": "Meals", "total": "12,50"})
    assert r.get_json()["item"]["total"] == 12.5 and r.get_json()["item"]["reviewed"] == 1
    xl = web.get("/api/studio/expenses/lisbon-trip/download/expense-report.xlsx")
    assert xl.status_code == 200 and xl.data[:2] == b"PK"
    assert web.post("/api/studio/expenses/lisbon-trip", headers=H, json={"home_currency": "euro"}).status_code == 400
    assert web.delete(f"/api/studio/expenses/items/{item['id']}", headers=H).status_code == 200
    assert web.get("/api/studio/expenses").get_json()["trips"] == []


def test_scan_api_files_into_the_chosen_project(web, env):
    p = web.post("/api/studio/projects", headers=H, json={"name": "Field notes"}).get_json()
    folder = p["folder"]
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "note", "title": "Desk", "project": p["id"],
                       "pages": [(io.BytesIO(_photo(1)), "p1.jpg")]})
    saved = r.get_json()["saved"]
    assert r.status_code == 200 and (env / "inbox" / folder / saved[0]).exists()
    assert not (env / "inbox" / saved[0]).exists()
    r = web.post("/api/studio/scan", headers=H, content_type="multipart/form-data",
                 data={"kind": "note", "project": "nope00", "pages": [(io.BytesIO(_photo(1)), "p1.jpg")]})
    assert r.status_code == 400


def test_scan_page_holds_receipts_and_asks_where_it_goes():
    root = CLIENT / "static" / "studio"
    js, html = (root / "studio.js").read_text(), (CLIENT / "templates" / "studio.html").read_text()
    assert 'href="#/expenses" data-route="expenses"' not in html  # one Scan page in the menu
    assert 'history.replaceState(null, "", "#/scan?tab=receipts")' in js  # old links still work
    assert 'id="scan-proj"' in js and 'fd.append("project", pid)' in js
    assert "Into the Inbox on the computer" in js  # a phone never picks the project
    assert "data-pair" in js and "Use your phone" in js
