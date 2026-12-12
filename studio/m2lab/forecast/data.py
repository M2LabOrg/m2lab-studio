"""Load dated tables safely and turn them into regular time series.

Dropped files are untrusted, so reading is defensive: size and row limits,
spreadsheets opened read-only with cached values (formulas are never
evaluated, macros never run), and every name that ends up in a chart or a
report is treated as plain text by the writers.

Works with two layouts:

* **wide**: one row per date, one column per measure (``date, sales, price``)
* **long**: several rows per date, split by category columns
  (``month, region, product, units, price``). Category columns become the
  hierarchy (product → region → total).
"""

from __future__ import annotations

import csv
import io
import math
import re
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

MAX_BYTES = 50 * 1024 * 1024
MAX_ROWS = 250_000
MAX_COLS = 200
MAX_CATEGORIES = 60       # distinct values for a column to count as a category
MAX_SERIES = 400          # bottom-level series in a hierarchy

FREQS = {
    # code: (label, season length, typical days between points)
    "H": ("hourly", 24, 1 / 24),
    "D": ("daily", 7, 1),
    "W": ("weekly", 52, 7),
    "M": ("monthly", 12, 30.4),
    "Q": ("quarterly", 4, 91.3),
    "Y": ("yearly", 1, 365.25),
}
DEFAULT_HORIZON = {"H": 48, "D": 28, "W": 13, "M": 12, "Q": 8, "Y": 3}

_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M",
                 "%Y-%m-%dT%H:%M", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%Y%m%d", "%Y-%m", "%Y/%m", "%b %Y",
                 "%B %Y", "%b-%y", "%b-%Y", "%m/%Y")
_QUARTER = re.compile(r"^\s*(\d{4})\s*[- ]?\s*Q([1-4])\s*$", re.I)
_QUARTER2 = re.compile(r"^\s*Q([1-4])\s*[- ]?\s*(\d{4})\s*$", re.I)
_NUM_CLEAN = re.compile(r"[\s,$€£¥%]")
_DATE_NAME = re.compile(r"(?i)\b(date|time|period|month|week|day|year|quarter|ds|timestamp)\b|_date$|^date")


class DataError(ValueError):
    """A file that cannot be used for forecasting, with a plain-language reason."""


# ── reading ────────────────────────────────────────────────────────────────
@dataclass
class Table:
    name: str
    columns: list[str]
    rows: list[list]
    truncated: bool = False


def read_tables(path: Path) -> list[Table]:
    path = Path(path)
    if path.is_symlink():
        raise DataError("Symbolic links are not read.")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise DataError(f"File is too large for forecasting ({size // 1_048_576} MB, limit {MAX_BYTES // 1_048_576} MB).")
    ext = path.suffix.lower()
    if ext in {".xlsx", ".xlsm"}:
        return _read_xlsx(path)
    if ext in {".csv", ".tsv", ".txt"}:
        return [_read_csv(path)]
    raise DataError(f"{ext or 'This file type'} is not a table. Use CSV or Excel (.xlsx).")


def _read_csv(path: Path) -> Table:
    raw = path.read_bytes()[:MAX_BYTES].decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows, truncated = [], False
    for i, r in enumerate(csv.reader(io.StringIO(raw), dialect)):
        if i > MAX_ROWS:
            truncated = True
            break
        rows.append([c.strip() for c in r[:MAX_COLS]])
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        raise DataError("The file is empty.")
    return Table(path.stem, _header(rows[0]), rows[1:], truncated)


def _read_xlsx(path: Path) -> list[Table]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)  # cached values only: no formulas, no macros
    out = []
    try:
        for ws in wb.worksheets[:20]:
            rows, truncated = [], False
            for i, r in enumerate(ws.iter_rows(values_only=True)):
                if i > MAX_ROWS:
                    truncated = True
                    break
                r = list(r[:MAX_COLS])
                if any(v not in (None, "") for v in r):
                    rows.append(r)
            if len(rows) >= 3:
                out.append(Table(ws.title, _header(rows[0]), rows[1:], truncated))
    finally:
        wb.close()
    if not out:
        raise DataError("No sheet with a table was found.")
    return out


def _header(row: list) -> list[str]:
    cols, seen = [], set()
    for i, c in enumerate(row):
        name = re.sub(r"\s+", " ", str(c if c is not None else "")).strip()[:60] or f"column_{i + 1}"
        base, n = name, 2
        while name in seen:
            name, n = f"{base}_{n}", n + 1
        seen.add(name)
        cols.append(name)
    return cols


# ── value parsing ──────────────────────────────────────────────────────────
def parse_number(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    s = str(v).strip()
    if not s or s.lower() in {"na", "n/a", "nan", "null", "none", "-", "—"}:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = _NUM_CLEAN.sub("", s.strip("()"))
    if s.count(".") > 1 or not re.fullmatch(r"[-+]?\d*\.?\d+(e[-+]?\d+)?", s, re.I):
        return None
    x = float(s)
    return -x if neg else x


def parse_date(v) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if v is None or isinstance(v, (bool, float)):
        return None
    if isinstance(v, int):
        return datetime(v, 1, 1) if 1800 <= v <= 2200 else None
    s = str(v).strip()[:40]
    if not s:
        return None
    m = _QUARTER.match(s) or _QUARTER2.match(s)
    if m:
        y, q = (int(m.group(1)), int(m.group(2))) if _QUARTER.match(s) else (int(m.group(2)), int(m.group(1)))
        return datetime(y, 3 * (q - 1) + 1, 1)
    if re.fullmatch(r"\d{4}", s):
        y = int(s)
        return datetime(y, 1, 1) if 1800 <= y <= 2200 else None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ── detection ──────────────────────────────────────────────────────────────
@dataclass
class Schema:
    table: str
    date_column: str | None
    numeric: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    layout: str = "wide"
    frequency: str | None = None
    n_dates: int = 0
    confidence: float = 0.0
    reason: str = ""

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def detect(table: Table) -> Schema:
    """Find the date column, numeric measures and category columns."""
    cols, rows = table.columns, table.rows
    sample = rows[:2000]
    best, best_score = None, 0.0
    for j, c in enumerate(cols):
        vals = [r[j] for r in sample if j < len(r) and r[j] not in (None, "")]
        if len(vals) < 3:
            continue
        parsed = [parse_date(v) for v in vals]
        ok = sum(p is not None for p in parsed) / len(vals)
        if all(isinstance(v, int) or (isinstance(v, str) and v.isdigit()) for v in vals) and not _DATE_NAME.search(c):
            ok *= 0.3  # a column of plain integers is a date only if its name says so
        score = ok + (0.2 if _DATE_NAME.search(c) else 0)
        if ok >= 0.9 and score > best_score:
            best, best_score = c, score
    if best is None:
        return Schema(table.name, None, reason="No column with dates was found.")
    di = cols.index(best)
    numeric, cats = [], []
    for j, c in enumerate(cols):
        if j == di:
            continue
        vals = [r[j] for r in sample if j < len(r) and r[j] not in (None, "")]
        if not vals:
            continue
        nums = [parse_number(v) for v in vals]
        share = sum(x is not None for x in nums) / len(vals)
        if share >= 0.9:
            numeric.append(c)
        elif share < 0.2:
            distinct = {str(v).strip() for v in (r[j] for r in rows) if v not in (None, "")}
            if 1 < len(distinct) <= MAX_CATEGORIES:
                cats.append(c)
    dates = [parse_date(r[di]) for r in rows if di < len(r)]
    dates = [d for d in dates if d]
    uniq = sorted(set(dates))
    layout = "long" if len(dates) > len(uniq) * 1.2 and cats else "wide"
    freq = infer_frequency(uniq)
    conf = 0.0
    if numeric and freq and len(uniq) >= 8:
        conf = 0.9 if len(uniq) >= 24 else 0.7
    elif numeric and len(uniq) >= 4:
        conf = 0.5
    reason = (f"Dates in '{best}' ({FREQS[freq][0] if freq else 'irregular'}, {len(uniq)} periods), "
              f"{len(numeric)} numeric column(s)" + (f", split by {', '.join(cats)}" if layout == "long" else ""))
    return Schema(table.name, best, numeric, cats if layout == "long" else [], layout, freq, len(uniq), conf, reason)


def detect_file(path: Path) -> tuple[Table, Schema]:
    """Pick the table in a file that looks most like a time series."""
    best = None
    for t in read_tables(path):
        s = detect(t)
        if best is None or (s.confidence, s.n_dates) > (best[1].confidence, best[1].n_dates):
            best = (t, s)
    assert best is not None
    return best


def infer_frequency(dates: list[datetime]) -> str | None:
    if len(dates) < 3:
        return None
    gaps = np.diff([d.timestamp() for d in dates]) / 86400.0
    gaps = gaps[gaps > 0]
    if not len(gaps):
        return None
    g = float(np.median(gaps))
    for code, (_, _, days) in FREQS.items():
        if abs(g - days) <= max(days * 0.12, 0.01):
            return code
    if 27 <= g <= 32:
        return "M"
    if 88 <= g <= 93:
        return "Q"
    if 360 <= g <= 368:
        return "Y"
    return None


# ── calendar arithmetic ────────────────────────────────────────────────────
def _add_months(d: datetime, n: int) -> datetime:
    m = d.month - 1 + n
    return datetime(d.year + m // 12, m % 12 + 1, 1)


def period_start(d: datetime, freq: str) -> datetime:
    if freq == "M":
        return datetime(d.year, d.month, 1)
    if freq == "Q":
        return datetime(d.year, 3 * ((d.month - 1) // 3) + 1, 1)
    if freq == "Y":
        return datetime(d.year, 1, 1)
    if freq == "W":
        d0 = datetime(d.year, d.month, d.day)
        return d0 - timedelta(days=d0.weekday())
    if freq == "D":
        return datetime(d.year, d.month, d.day)
    return datetime(d.year, d.month, d.day, d.hour)


def step(d: datetime, freq: str, n: int = 1) -> datetime:
    if freq == "M":
        return _add_months(d, n)
    if freq == "Q":
        return _add_months(d, 3 * n)
    if freq == "Y":
        return datetime(d.year + n, 1, 1)
    if freq == "W":
        return d + timedelta(days=7 * n)
    if freq == "D":
        return d + timedelta(days=n)
    return d + timedelta(hours=n)


def date_range(start: datetime, end: datetime, freq: str) -> list[datetime]:
    out, d = [], start
    while d <= end and len(out) < MAX_ROWS:
        out.append(d)
        d = step(d, freq)
    return out


def fmt_date(d: datetime, freq: str) -> str:
    if freq == "M":
        return d.strftime("%Y-%m")
    if freq == "Q":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    if freq == "Y":
        return str(d.year)
    if freq == "H":
        return d.strftime("%Y-%m-%d %H:00")
    return d.strftime("%Y-%m-%d")


# ── building series ────────────────────────────────────────────────────────
@dataclass
class Panel:
    """Regular time index plus aligned series. NaN marks a missing period."""
    dates: list[datetime]
    freq: str
    target: str
    total: np.ndarray                         # target summed over all categories
    drivers: dict[str, np.ndarray]            # driver columns (mean over categories)
    hierarchy: list[str]                      # category columns, top level first
    bottom: dict[tuple, np.ndarray]           # (cat1, cat2, …) → target series
    bottom_drivers: dict[tuple, dict[str, np.ndarray]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def season_length(self) -> int:
        return FREQS[self.freq][1]


def build_panel(table: Table, schema: Schema, target: str, drivers: list[str] | None = None,
                hierarchy: list[str] | None = None, freq: str | None = None, aggregate: str = "sum") -> Panel:
    cols = table.columns
    if schema.date_column is None:
        raise DataError(schema.reason or "No date column.")
    if target not in cols:
        raise DataError(f"Column '{target}' was not found.")
    freq = freq or schema.frequency
    if freq not in FREQS:
        raise DataError("The dates are not evenly spaced (hourly, daily, weekly, monthly, quarterly or yearly).")
    drivers = [d for d in (drivers or []) if d in cols and d != target]
    hierarchy = [h for h in (hierarchy or []) if h in cols]
    di, ti = cols.index(schema.date_column), cols.index(target)
    xi = [cols.index(d) for d in drivers]
    hi = [cols.index(h) for h in hierarchy]
    notes: list[str] = []
    acc: dict[tuple, dict[datetime, list[float]]] = {}
    dacc: dict[tuple, dict[str, dict[datetime, list[float]]]] = {}
    skipped = 0
    for r in table.rows:
        if di >= len(r) or ti >= len(r):
            skipped += 1
            continue
        d, y = parse_date(r[di]), parse_number(r[ti])
        if d is None:
            skipped += 1
            continue
        p = period_start(d, freq)
        key = tuple(str(r[i]).strip() if i < len(r) and r[i] is not None else "(blank)" for i in hi)
        if y is not None:
            acc.setdefault(key, {}).setdefault(p, []).append(y)
        for name, i in zip(drivers, xi):
            x = parse_number(r[i]) if i < len(r) else None
            if x is not None:
                dacc.setdefault(key, {}).setdefault(name, {}).setdefault(p, []).append(x)
    if skipped:
        notes.append(f"{skipped} row(s) without a readable date were skipped.")
    if not acc:
        raise DataError(f"No numeric values in '{target}'.")
    if len(acc) > MAX_SERIES:
        raise DataError(f"Too many series ({len(acc)}); limit {MAX_SERIES}. Choose fewer hierarchy columns.")
    all_dates = sorted({p for s in acc.values() for p in s})
    index = date_range(all_dates[0], all_dates[-1], freq)
    pos = {d: i for i, d in enumerate(index)}
    agg = np.sum if aggregate == "sum" else np.mean
    bottom: dict[tuple, np.ndarray] = {}
    for key, s in sorted(acc.items()):
        arr = np.full(len(index), np.nan)
        for p, vals in s.items():
            arr[pos[p]] = float(agg(vals))
        bottom[key] = arr
    bottom_drivers: dict[tuple, dict[str, np.ndarray]] = {}
    for key, dd in dacc.items():
        bottom_drivers[key] = {}
        for name, s in dd.items():
            arr = np.full(len(index), np.nan)
            for p, vals in s.items():
                arr[pos[p]] = float(np.mean(vals))
            bottom_drivers[key][name] = arr
    stack = np.vstack(list(bottom.values()))
    present = ~np.isnan(stack)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        combined = np.nansum(stack, axis=0) if aggregate == "sum" else np.nanmean(stack, axis=0)
    total = np.where(present.any(axis=0), combined, np.nan)
    drv = {}
    for name in drivers:
        arrs = [bottom_drivers.get(k, {}).get(name) for k in bottom]
        arrs = [a for a in arrs if a is not None]
        if arrs:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                drv[name] = np.nanmean(np.vstack(arrs), axis=0) if len(arrs) > 1 else arrs[0]
    if table.truncated:
        notes.append(f"Only the first {MAX_ROWS:,} rows were read.")
    return Panel(index, freq, target, total, drv, hierarchy, bottom, bottom_drivers, notes)
