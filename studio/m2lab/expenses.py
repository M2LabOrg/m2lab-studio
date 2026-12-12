"""Expense reports from scanned receipts.

Every receipt that is approved (or that passes without needing review) is added to a trip. A trip is
just a name: "Lisbon trip". The phone scanner puts it in the file name
(``receipt--lisbon-trip--….jpg``); a folder of receipts dropped on the computer uses the folder name;
anything else goes to "Unfiled receipts". The reviewer can move a receipt to another trip by editing its
"trip" field.

For each trip the Studio keeps an Excel workbook, a CSV and a short report that a finance team can take
as they are. Amounts in other currencies are converted with rates the user types (no rate service is
called: nothing leaves the computer).

Stdlib + openpyxl (already a dependency).
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from .extract.receipts import CATEGORIES, parse_amount

UNFILED = "unfiled"
_LOCK = threading.Lock()


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:60] or UNFILED


def default_name(trip: str) -> str:
    if trip == UNFILED:
        return "Unfiled receipts"
    return trip.replace("-", " ").strip().capitalize()


def trip_for(fx: dict) -> tuple[str, str]:
    """(slug, display name) of the trip a receipt belongs to."""
    tb = fx.get("title_block") or {}
    if tb.get("trip", {}).get("value"):
        name = str(tb["trip"]["value"])[:80]
        return slug(name), name
    info = fx.get("scan") or {}
    if info.get("group"):
        return info["group"], info.get("group_name") or default_name(info["group"])
    return UNFILED, default_name(UNFILED)


class Expenses:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trips (slug TEXT PRIMARY KEY, name TEXT, home_currency TEXT DEFAULT '',
                    rates TEXT DEFAULT '{}', created_at REAL);
                CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT UNIQUE, trip TEXT,
                    job_id TEXT, file_id TEXT, file TEXT, merchant TEXT, date TEXT, total REAL, currency TEXT,
                    tax REAL, category TEXT, payment TEXT, reviewed INTEGER, preview TEXT, added_at REAL);
                CREATE INDEX IF NOT EXISTS items_trip ON items(trip);
            """)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ── trips ───────────────────────────────────────────────────────────────
    def ensure_trip(self, trip: str, name: str | None = None) -> None:
        with _LOCK, self._db() as db:
            db.execute("INSERT OR IGNORE INTO trips(slug, name, created_at) VALUES (?,?,?)",
                       (trip, (name or default_name(trip))[:80], time.time()))

    def set_trip(self, trip: str, name: str | None = None, home_currency: str | None = None,
                 rates: dict | None = None) -> dict:
        self.ensure_trip(trip)
        with _LOCK, self._db() as db:
            if name:
                db.execute("UPDATE trips SET name=? WHERE slug=?", (str(name)[:80], trip))
            if home_currency is not None:
                db.execute("UPDATE trips SET home_currency=? WHERE slug=?", (str(home_currency).upper()[:3], trip))
            if rates is not None:
                clean = {str(k).upper()[:3]: float(v) for k, v in rates.items()
                         if re.fullmatch(r"[A-Za-z]{3}", str(k)) and _pos(v)}
                db.execute("UPDATE trips SET rates=? WHERE slug=?", (json.dumps(clean), trip))
        return self.trip(trip)

    def trips(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT t.slug, t.name, t.home_currency, t.rates, COUNT(i.id) AS n, MIN(i.date) AS first, "
                              "MAX(i.date) AS last, MAX(i.added_at) AS updated FROM trips t LEFT JOIN items i "
                              "ON i.trip = t.slug GROUP BY t.slug ORDER BY updated DESC").fetchall()
        out = []
        for r in rows:
            if not r["n"]:
                continue
            t = self.trip(r["slug"])
            out.append({k: t[k] for k in ("slug", "name", "count", "first", "last", "totals", "home_total",
                                          "home_currency", "unreviewed")})
        return out

    def trip(self, trip: str) -> dict:
        with self._db() as db:
            t = db.execute("SELECT * FROM trips WHERE slug=?", (trip,)).fetchone()
            items = [dict(r) for r in db.execute("SELECT * FROM items WHERE trip=? ORDER BY date, id", (trip,))]
        rates = json.loads(t["rates"] or "{}") if t else {}
        home = (t["home_currency"] if t else "") or ""
        totals: dict[str, float] = {}
        by_cat: dict[str, dict[str, float]] = {}
        home_total, missing = 0.0, set()
        for it in items:
            cur = it["currency"] or "?"
            totals[cur] = round(totals.get(cur, 0) + (it["total"] or 0), 2)
            cat = by_cat.setdefault(it["category"] or "Other", {})
            cat[cur] = round(cat.get(cur, 0) + (it["total"] or 0), 2)
            if home:
                rate = 1.0 if cur == home else rates.get(cur)
                if rate is None:
                    missing.add(cur)
                    it["home_amount"] = None
                else:
                    it["home_amount"] = round((it["total"] or 0) * rate, 2)
                    home_total += it["home_amount"]
        dates = [i["date"] for i in items if i["date"]]
        return {"slug": trip, "name": (t["name"] if t else None) or default_name(trip), "items": items,
                "count": len(items), "first": min(dates) if dates else None, "last": max(dates) if dates else None,
                "totals": totals, "by_category": by_cat, "home_currency": home, "rates": rates,
                "home_total": round(home_total, 2) if home and not missing else None,
                "missing_rates": sorted(missing), "unreviewed": sum(1 for i in items if not i["reviewed"]),
                "categories": list(CATEGORIES) + ["Other"]}

    # ── receipts ────────────────────────────────────────────────────────────
    def record(self, fx: dict, job_id: str, reviewed: bool, preview: str = "") -> dict:
        """Add (or update) one receipt. Re-processing the same file updates its row instead of adding a twin."""
        tb = fx.get("title_block") or {}
        v = lambda k: str(tb.get(k, {}).get("value") or "").strip()  # noqa: E731
        trip, name = trip_for(fx)
        self.ensure_trip(trip, name)
        row = {"sha256": fx.get("sha256") or f"{job_id}:{fx['file_id']}", "trip": trip, "job_id": job_id,
               "file_id": fx["file_id"], "file": fx.get("name", ""), "merchant": v("merchant")[:80],
               "date": v("date")[:10], "total": parse_amount(v("total")), "currency": v("currency").upper()[:12],
               "tax": parse_amount(v("tax")), "category": v("category")[:40] or "Other", "payment": v("payment")[:40],
               "reviewed": int(bool(reviewed)), "preview": preview, "added_at": time.time()}
        with _LOCK, self._db() as db:
            # column names are this function's own fixed keys; values are bound parameters
            db.execute(f"INSERT INTO items({','.join(row)}) VALUES ({','.join('?' * len(row))}) "  # nosec B608
                       f"ON CONFLICT(sha256) DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in row if k != 'sha256')}",
                       list(row.values()))
        return row

    def find_duplicate(self, fx: dict) -> dict | None:
        """An earlier receipt (another file) with the same merchant, date and total."""
        tb = fx.get("title_block") or {}
        total = parse_amount(tb.get("total", {}).get("value"))
        d = str(tb.get("date", {}).get("value") or "")[:10]
        if total is None or not d:
            return None
        with self._db() as db:
            rows = db.execute("SELECT i.*, t.name AS trip_name FROM items i LEFT JOIN trips t ON t.slug = i.trip "
                              "WHERE date=? AND abs(total-?)<0.005 AND sha256<>?", (d, total, fx.get("sha256", ""))).fetchall()
        merchant = re.sub(r"\W", "", str(tb.get("merchant", {}).get("value") or "").lower())
        for r in rows:
            if not merchant or not r["merchant"] or re.sub(r"\W", "", r["merchant"].lower()) == merchant:
                return dict(r)
        return None

    def update_item(self, item_id: int, changes: dict) -> dict | None:
        allowed = {"merchant": 80, "date": 10, "currency": 12, "category": 40, "payment": 40}
        sets, vals = [], []
        for k, n in allowed.items():
            if k in changes:
                sets.append(f"{k}=?")
                vals.append(str(changes[k] or "").strip()[:n] if k != "currency" else str(changes[k] or "").upper()[:12])
        for k in ("total", "tax"):
            if k in changes:
                sets.append(f"{k}=?")
                vals.append(parse_amount(str(changes[k])) if changes[k] not in (None, "") else None)
        if "trip" in changes and str(changes["trip"]).strip():
            t = slug(changes["trip"])
            self.ensure_trip(t, str(changes["trip"]).strip())
            sets.append("trip=?")
            vals.append(t)
        if not sets:
            return self.item(item_id)
        with _LOCK, self._db() as db:  # column names come from `allowed` above
            db.execute(f"UPDATE items SET {','.join(sets)}, reviewed=1 WHERE id=?", [*vals, item_id])  # nosec B608
        return self.item(item_id)

    def item(self, item_id: int) -> dict | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return dict(r) if r else None

    def delete_item(self, item_id: int) -> dict | None:
        it = self.item(item_id)
        if it:
            with _LOCK, self._db() as db:
                db.execute("DELETE FROM items WHERE id=?", (item_id,))
        return it

    # ── reports ─────────────────────────────────────────────────────────────
    def write_reports(self, trip: str, out_dir: Path) -> dict:
        t = self.trip(trip)
        out_dir = Path(out_dir) / "expenses" / trip
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_csv(t, out_dir / "expenses.csv")
        _write_xlsx(t, out_dir / "expense-report.xlsx")
        (out_dir / "expense-report.md").write_text(_markdown(t), encoding="utf-8")
        return {"dir": str(out_dir), "files": ["expense-report.xlsx", "expenses.csv", "expense-report.md"]}


def _pos(v) -> bool:
    try:
        return float(v) > 0
    except (TypeError, ValueError):
        return False


COLUMNS = [("date", "Date"), ("merchant", "Merchant"), ("category", "Category"), ("total", "Amount"),
           ("currency", "Currency"), ("tax", "Tax included"), ("payment", "Paid with"), ("file", "Receipt file")]


def _money(v) -> str:
    return "" if v is None else f"{v:,.2f}"


def _write_csv(t: dict, path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        head = [h for _, h in COLUMNS] + ([f"Amount in {t['home_currency']}"] if t["home_currency"] else []) + ["Checked by you"]
        w.writerow(head)
        for it in t["items"]:
            row = [_csv_safe(it.get(k)) for k, _ in COLUMNS]
            if t["home_currency"]:
                row.append(it.get("home_amount"))
            row.append("yes" if it["reviewed"] else "no")
            w.writerow(row)


def _csv_safe(v):
    """Values come from photos of paper: never let one start a spreadsheet formula."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _write_xlsx(t: dict, path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Expenses"
    bold, head_fill = Font(bold=True), PatternFill("solid", fgColor="F3EEE4")
    ws.append([t["name"]])
    ws["A1"].font = Font(bold=True, size=14)
    period = f"{t['first']} to {t['last']}" if t["first"] else "no dates yet"
    ws.append([f"{t['count']} receipt(s), {period}. Made with M2Lab Studio from scanned receipts; check before you submit."])
    ws.append([])
    head = [h for _, h in COLUMNS] + ([f"Amount in {t['home_currency']}"] if t["home_currency"] else []) + ["Checked by you"]
    ws.append(head)
    for c in ws[4]:
        c.font, c.fill = bold, head_fill
    for it in t["items"]:
        row = [_csv_safe(it.get(k)) for k, _ in COLUMNS]
        if t["home_currency"]:
            row.append(it.get("home_amount"))
        row.append("yes" if it["reviewed"] else "no")
        ws.append(row)
    last = ws.max_row
    ws.append([])
    for cur, amount in sorted(t["totals"].items()):
        ws.append(["", f"Total in {cur}", "", amount, cur])
        ws.cell(ws.max_row, 2).font = bold
    if t["home_currency"] and t["items"] and t["missing_rates"]:
        # a SUM would silently leave out the receipts with no rate: say so instead, like the app does
        ws.append(["", f"Total in {t['home_currency']}", "",
                   f"needs a rate for {', '.join(t['missing_rates'])}", t["home_currency"]])
        ws.cell(ws.max_row, 2).font = bold
    elif t["home_currency"] and t["items"]:
        col = len(COLUMNS) + 1
        letter = ws.cell(4, col).column_letter
        ws.append(["", f"Total in {t['home_currency']}", "", f"=SUM({letter}5:{letter}{last})", t["home_currency"]])
        ws.cell(ws.max_row, 2).font = bold
    for col, width in zip("ABCDEFGHIJ", (12, 30, 14, 12, 10, 12, 16, 44, 16, 14)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=5, min_col=4, max_col=6):
        for c in row:
            if isinstance(c.value, float):
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right")
    s = wb.create_sheet("By category")
    s.append(["Category", "Currency", "Amount"])
    for c in s[1]:
        c.font, c.fill = bold, head_fill
    for cat, per in sorted(t["by_category"].items()):
        for cur, amount in sorted(per.items()):
            s.append([cat, cur, amount])
    s.column_dimensions["A"].width = 18
    wb.save(path)


def _markdown(t: dict) -> str:
    lines = [f"# {t['name']}", ""]
    period = f"{t['first']} to {t['last']}" if t["first"] else "no dates yet"
    lines += [f"{t['count']} receipt(s), {period}."]
    if t["unreviewed"]:
        lines += [f"{t['unreviewed']} receipt(s) were added without your review; check them before you submit."]
    lines += ["", "| Date | Merchant | Category | Amount | Paid with |", "|---|---|---|---:|---|"]
    for it in t["items"]:
        cell = lambda s: str(s or "").replace("|", "/")  # noqa: E731
        lines.append(f"| {cell(it['date'])} | {cell(it['merchant'])} | {cell(it['category'])} | "
                     f"{_money(it['total'])} {cell(it['currency'])} | {cell(it['payment'])} |")
    lines += ["", "## Totals", ""]
    lines += [f"- {cur}: {_money(v)}" for cur, v in sorted(t["totals"].items())]
    if t["home_total"] is not None:
        lines.append(f"- All together in {t['home_currency']}: {_money(t['home_total'])} "
                     "(rates you entered: " + (", ".join(f"1 {k} = {v} {t['home_currency']}" for k, v in t["rates"].items()) or "none needed") + ")")
    lines += ["", "## By category", ""]
    for cat, per in sorted(t["by_category"].items()):
        lines.append(f"- {cat}: " + ", ".join(f"{_money(v)} {cur}" for cur, v in sorted(per.items())))
    lines += ["", "_Read from photos of receipts by M2Lab Studio. Keep the original receipts._", ""]
    return "\n".join(lines)
