"""Read any table a person has: CSV, Excel and OpenDocument (ODS), the same way everywhere in Studio.

The inbox, forecasting and extensions share this reader, so a file that opens in one opens in all of them.

* ``rows(path)`` streams every row with its sheet and row number, so a very large file never fills the memory.
* ``read(path)`` keeps up to a number of rows for each sheet, and counts the rest.
* ``find_tables(sheet)`` finds the tables in a sheet: the row of column names can sit under a title and notes, and
  lines under the table are kept as notes, not as data.

Files are untrusted. Formulas are never worked out (the values saved in the file are used) and macros never run.
XML that declares its own entities is refused, and the unpacked size of a spreadsheet is limited.
"""

from __future__ import annotations

import csv
import io
import itertools
import math
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.parsers import expat

EXCEL, ODS, TEXT = {".xlsx", ".xlsm"}, {".ods"}, {".csv", ".tsv", ".txt"}
EXTENSIONS = EXCEL | ODS | TEXT
MAX_COLS = 500
MAX_SHEETS = 200
MAX_UNPACKED = 4 * 1024 ** 3      # official open data tables unpack to more than 1 GB; they are read as a stream
MAX_IN_MEMORY = 400 * 1024 ** 2   # the parts of an Excel file that must be held whole
MAX_TEXT = 200 * 1024 ** 2
LOOK = 80                         # the column names are looked for in the first rows of a sheet

_NUM = re.compile(r"^[£$€]?\s*[-+\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:e[-+]?\d+)?\s*%?$", re.I)
_YEAR = re.compile(r"^(?:19|20)\d\d$")
_DECIMAL_COMMA = re.compile(r"^-?\d+,\d{1,2}$|^-?\d+,\d{4,}$|^-?\d{1,3}(?:\.\d{3})+,\d+$")


class SheetError(ValueError):
    """The file cannot be read as a table. The message is written for the person using the page."""


# ── cells ───────────────────────────────────────────────────────────────────
def text(v) -> str:
    """A cell as a person would write it: 12 not 12.0, 2025-03-31 not 2025-03-31 00:00:00."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            return ""
        return str(int(v)) if v == int(v) and abs(v) < 1e15 else f"{Decimal(f'{v:.15g}'):f}"
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d") if v.time() == time() else v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (date, time)):
        return v.isoformat()
    return " ".join(str(v).split())


def is_number(v) -> bool:
    if isinstance(v, bool) or v is None:
        return False
    if isinstance(v, (int, float)):
        return True
    s = str(v).strip()
    return bool(s) and any(c.isdigit() for c in s) and bool(_NUM.match(s))


def number(v) -> Decimal | None:
    """The exact number in a cell, or None. "3.7%" gives 3.7."""
    if not is_number(v):
        return None
    try:
        return Decimal(re.sub(r"[£$€,%\s]", "", text(v)).replace("\u2212", "-"))
    except InvalidOperation:
        return None


def _percent(v) -> str:
    """0.037037 in a cell shown as a percentage is what a person reads as 3.7037%."""
    return f"{text(float(Decimal(f'{float(v):.12g}') * 100))}%"


def column_letter(i: int) -> str:
    """0 gives A, 26 gives AA, as spreadsheets name their columns."""
    out, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


# ── streams of rows ─────────────────────────────────────────────────────────
Row = tuple[str, bool, int, list]  # sheet name, hidden, row number as the spreadsheet shows it, cells


def rows(path: Path) -> Iterator[Row]:
    """Every row that holds something, in the order of the file."""
    path = Path(path)
    if path.is_symlink():
        raise SheetError("Symbolic links are not read.")
    ext = path.suffix.lower()
    if ext not in EXTENSIONS:
        raise SheetError(f"{ext or 'This file type'} is not a table. Use CSV, Excel (.xlsx) or OpenDocument (.ods).")
    with open(path, "rb") as fh:
        zipped = fh.read(4) == b"PK\x03\x04"
    if zipped != (ext not in TEXT):
        raise SheetError(f"This file is named {ext}, but it holds something else.")
    source = _csv(path) if ext in TEXT else _xlsx(path) if ext in EXCEL else _ods(path)
    try:
        for name, hidden, n, cells in source:
            while cells and cells[-1] in (None, ""):
                cells.pop()
            if any(c not in (None, "") for c in cells):
                yield name, hidden, n, cells
    except (zipfile.BadZipFile, KeyError, expat.ExpatError, EOFError, RuntimeError, NotImplementedError) as exc:
        raise SheetError("This spreadsheet could not be opened. It may be damaged or locked with a password.") from exc


def _delimiter(sample: str, ext: str) -> str:
    """The separator that splits the first lines into the most even table."""
    if ext == ".tsv":
        return "\t"
    best, top = ",", 0.0
    for d in ",;\t|":
        widths = [len(r) for r in itertools.islice(csv.reader(io.StringIO(sample), delimiter=d), LOOK) if any(r)]
        wide = [w for w in widths if w > 1]
        if not wide:
            continue
        mode = max(set(wide), key=wide.count)
        score = wide.count(mode) / len(widths) * (1 + min(mode, 50) / 1000)  # evenness first, then more columns
        if score > top:
            best, top = d, score
    return best


def decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _csv(path: Path) -> Iterator[Row]:
    if path.stat().st_size > MAX_TEXT:
        raise SheetError(f"This file is over {MAX_TEXT // 1024 ** 2} MB.")
    body = decode(path.read_bytes())
    if "\x00" in body[:4096]:
        raise SheetError("This file is not text.")
    # whole lines only, so the last line of the sample is not half a row
    sample = body[:20000] if len(body) <= 20000 else body[:20000].rsplit("\n", 1)[0]
    d = _delimiter(sample, path.suffix.lower())
    comma = False
    if d == ";":  # a semicolon file usually comes from a computer that writes 3,5 for three and a half
        cells = [c.strip() for r in itertools.islice(csv.reader(io.StringIO(sample), delimiter=d), 500) for c in r]
        comma = any(_DECIMAL_COMMA.match(c) for c in cells) and not any(re.match(r"^-?\d+(?:,\d{3})*\.\d{1,2}$", c) for c in cells)
    was = csv.field_size_limit(10_000_000)
    try:
        for n, r in enumerate(csv.reader(io.StringIO(body), delimiter=d), start=1):
            r = [c.strip() for c in r[:MAX_COLS]]
            if comma:
                r = [c.replace(".", "").replace(",", ".") if re.match(r"^-?[\d.]*\d(?:,\d+)?$", c) else c for c in r]
            yield path.stem, False, n, r
    except csv.Error as exc:
        raise SheetError("This text file could not be split into columns.") from exc
    finally:
        csv.field_size_limit(was)


def _unpacked(z: zipfile.ZipFile, held: Callable[[str], bool]) -> None:
    sizes = z.infolist()
    if sum(i.file_size for i in sizes) > MAX_UNPACKED or sum(i.file_size for i in sizes if held(i.filename)) > MAX_IN_MEMORY:
        raise SheetError("This spreadsheet is too large when unpacked.")


def _declares(fh) -> bool:
    """Does this XML have a DOCTYPE? It can only stand before the first element, however long the comments before it."""
    seen: list[bool] = []
    p = expat.ParserCreate()
    p.StartDoctypeDeclHandler = lambda *a: seen.append(True)
    p.StartElementHandler = lambda *a: seen.append(False)
    head = b""
    while not seen and (part := fh.read(4096)):
        head = part
        try:
            p.Parse(part, False)
        except expat.ExpatError:
            break
    return seen[0] if seen else b"<!" in head.replace(b"\0", b"").replace(b"<!--", b"")


def no_entities(z: zipfile.ZipFile) -> None:
    """Office files never declare entities. One that does is a trap ("billion laughs")."""
    for i in z.infolist():
        with z.open(i) as fh:  # a part may have any name, so go by what it holds
            is_xml = fh.read(200).replace(b"\0", b"").lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n").startswith(b"<")
        if is_xml:
            with z.open(i) as fh:
                if _declares(fh):
                    raise SheetError("This file holds code that Studio does not run.")


def _xlsx(path: Path) -> Iterator[Row]:
    from openpyxl import load_workbook

    with zipfile.ZipFile(path) as z:
        _unpacked(z, lambda n: "sharedStrings" in n or "styles" in n)
        no_entities(z)
    wb = load_workbook(path, read_only=True, data_only=True, keep_links=False)  # cached values only: no formulas, no macros
    try:
        for ws in wb.worksheets[:MAX_SHEETS]:
            ws.reset_dimensions()  # the size written in the file can be wrong, or enormous
            hidden = ws.sheet_state != "visible"
            for n, r in enumerate(ws.iter_rows(), start=1):
                cells = []
                for c in r[:MAX_COLS]:
                    v = c.value
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and "%" in (c.number_format or ""):
                        v = _percent(v)
                    cells.append(v)
                yield ws.title, hidden, n, cells
    finally:
        wb.close()


_T, _O, _X = ("urn:oasis:names:tc:opendocument:xmlns:table:1.0 ", "urn:oasis:names:tc:opendocument:xmlns:office:1.0 ",
              "urn:oasis:names:tc:opendocument:xmlns:text:1.0 ")
_CELLS = {_T + "table-cell", _T + "covered-table-cell"}


class _Ods:
    """Turns the XML of an ODS file into rows, one piece at a time."""

    def __init__(self):
        self.ready: list[Row] = []
        self.name, self.hidden, self.row, self.sheets, self.depth = "", False, 0, 0, 0
        self.cells: list | None = None
        self.gap = 0           # empty cells not added yet: a sheet ends in thousands of them
        self.cell: dict | None = None
        self.words: list[str] = []
        self.quiet = 0         # inside a comment
        self.hide: set[str] = set()
        self.style = ""

    def start(self, tag: str, a: dict) -> None:
        if tag in _CELLS:
            if self.depth == 1 and self.cells is not None:
                self.cell, self.words = a if tag == _T + "table-cell" else {_T + "number-columns-repeated": a.get(_T + "number-columns-repeated", "1")}, []
        elif tag == _X + "p" and self.cell is not None and self.words:
            self.words.append(" ")
        elif tag in (_X + "s", _X + "tab", _X + "line-break"):
            self.words.append(" ")
        elif tag == _T + "table-row" and self.depth == 1:
            self.cells, self.gap = [], 0
            self.times = max(1, int(a.get(_T + "number-rows-repeated", 1)))
        elif tag == _T + "table":
            self.depth += 1
            if self.depth == 1:
                self.sheets += 1
                self.name, self.row = a.get(_T + "name", f"Sheet {self.sheets}"), 0
                self.hidden = a.get(_T + "style-name", "") in self.hide
        elif tag == _O + "annotation":
            self.quiet += 1
        elif tag.endswith(":style:1.0 style"):
            self.style = next((v for k, v in a.items() if k.endswith(":style:1.0 name")), "")
        elif tag.endswith(":style:1.0 table-properties") and a.get(_T + "display") == "false":
            self.hide.add(self.style)

    def data(self, s: str) -> None:
        if self.cell is not None and not self.quiet:
            self.words.append(s)

    def end(self, tag: str) -> None:
        if tag in _CELLS:
            if self.cell is None or self.depth != 1:
                return
            v, times = self._value(self.cell), max(1, int(self.cell.get(_T + "number-columns-repeated", 1)))
            self.cell = None
            if v in (None, ""):
                self.gap += times
            elif len(self.cells) + self.gap < MAX_COLS:
                self.cells += [None] * self.gap
                self.cells += [v] * min(times, MAX_COLS - len(self.cells))
                self.gap = 0
        elif tag == _T + "table-row" and self.depth == 1 and self.cells is not None:
            if self.cells:
                self.ready += [(self.name, self.hidden, self.row + 1 + k, list(self.cells)) for k in range(min(self.times, 10_000))]
            self.row += self.times
            self.cells = None
        elif tag == _T + "table":
            self.depth -= 1
        elif tag == _O + "annotation":
            self.quiet -= 1

    def _value(self, a: dict):
        kind, words = a.get(_O + "value-type"), " ".join("".join(self.words).split())
        try:
            if kind in ("float", "currency"):
                v = float(a[_O + "value"])
                return int(v) if v == int(v) and abs(v) < 1e15 else v
            if kind == "percentage":
                return _percent(a[_O + "value"])
            if kind == "date":
                return datetime.fromisoformat(a[_O + "date-value"][:19])
            if kind == "boolean":
                return a[_O + "boolean-value"] == "true"
        except (KeyError, ValueError, OverflowError, InvalidOperation):
            pass
        return words or a.get(_O + "string-value") or None


def _ods(path: Path) -> Iterator[Row]:
    with zipfile.ZipFile(path) as z:
        _unpacked(z, lambda n: False)
        no_entities(z)
        made = _Ods()
        p = expat.ParserCreate(namespace_separator=" ")
        p.buffer_text, p.buffer_size = True, 65536
        p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = made.start, made.end, made.data

        def refuse(*_):
            raise SheetError("This spreadsheet holds code that Studio does not run.")

        p.EntityDeclHandler = refuse
        with z.open("content.xml") as fh:
            while piece := fh.read(1 << 20):
                p.Parse(piece, False)
                if made.sheets > MAX_SHEETS:
                    return
                yield from made.ready
                made.ready = []
            p.Parse(b"", True)
            yield from made.ready


# ── sheets kept in memory ───────────────────────────────────────────────────
@dataclass
class Sheet:
    name: str
    hidden: bool = False
    rows: list[tuple[int, list]] = field(default_factory=list)  # (row number, cells)
    count: int = 0            # rows that hold something, kept or not

    @property
    def truncated(self) -> bool:
        return self.count > len(self.rows)


def read(path: Path, keep: int = 250_000) -> list[Sheet]:
    out: dict[str, Sheet] = {}
    for name, hidden, n, cells in rows(path):
        s = out.setdefault(name, Sheet(name, hidden))
        s.count += 1
        if len(s.rows) < keep:
            s.rows.append((n, cells))
    return list(out.values())


# ── tables in a sheet ───────────────────────────────────────────────────────
@dataclass
class Table:
    sheet: str
    header: list[str]
    header_row: int            # as the spreadsheet numbers it
    rows: list[list]           # same width as the header
    numbers: list[int]         # the row number of each row
    columns: list[int]         # the position of each column in the sheet, from 0
    notes: list[str] = field(default_factory=list)   # the title and the lines above the table
    after: list[str] = field(default_factory=list)   # the lines under it
    count: int = 0
    hidden: bool = False
    repeated: list[str] = field(default_factory=list)  # column names used twice: what tells them apart is in a row above

    @property
    def truncated(self) -> bool:
        return self.count > len(self.rows)

    def cell(self, row: int, col: int) -> str:
        """The address of a cell, such as F34."""
        return f"{column_letter(self.columns[col])}{self.numbers[row]}"


def _filled(cells: list) -> list[int]:
    return [i for i, c in enumerate(cells) if c not in (None, "")]


def _names(cells: list) -> bool:
    """Could these cells be column names? Words, years and dates can; other numbers cannot."""
    return all(not is_number(cells[i]) or _YEAR.match(text(cells[i])) for i in _filled(cells))


def _head(found: list[tuple[int, list]]) -> int | None:
    """Where the row of column names is: words over most of the width of what comes under it."""
    look = found[:LOOK]
    wide = [len(_filled(c)) for _, c in look]
    for i, (_, cells) in enumerate(look):
        under = wide[i + 1:i + 9]
        if wide[i] < 2 or not _names(cells):
            continue
        if not under or max(under) < 2:
            continue
        usual = sorted(under)[len(under) // 2]
        if wide[i] >= .6 * max(usual, wide[i + 1]) and wide[i + 1] >= 2:
            return i
    return next((i for i, w in enumerate(wide) if w >= 2), None)


def header_names(cells: list, width: int) -> tuple[list[str], list[str]]:
    """(one name for each column, the names that were used more than once)."""
    out, twice = [], []
    for i in range(width):
        said = text(cells[i]) if i < len(cells) else ""
        base = name = said or f"Column {i + 1}"
        k = 2
        while name in out:
            if said and base not in twice:
                twice.append(base)
            name, k = f"{base} ({k})", k + 1
        out.append(name)
    return out, twice


def find_tables(sheet: Sheet) -> list[Table]:
    """The tables in a sheet, one under the other. A sheet with only words gives none."""
    left, out = sheet.rows, []
    while left:
        at = _head(left)
        if at is None:
            break
        n0, head = left[at]
        body, stop, nums = [], len(left), set()
        for j in range(at + 1, len(left)):
            n, cells = left[j]
            on = _filled(cells)
            blank_before = n > left[j - 1][0] + 1
            # another table starts after an empty line, with words where this one had numbers
            if blank_before and body and len(on) >= 2 and _names(cells) and nums & set(on) and j + 1 < len(left) \
                    and any(is_number(c) for c in left[j + 1][1]):
                stop = j
                break
            nums |= {i for i in on if is_number(cells[i])}
            body.append((n, cells))
        tail: list[str] = []
        width = max([len(head), *(len(c) for _, c in body)], default=len(head))
        while body and width >= 2 and len(_filled(body[-1][1])) == 1 and 0 in _filled(body[-1][1]) and not is_number(body[-1][1][0]):
            tail.insert(0, text(body.pop()[1][0]))  # footnotes
        if body:
            used = [i for i in range(width) if i < len(head) and head[i] not in (None, "") or any(i < len(c) and c[i] not in (None, "") for _, c in body)]
            names, twice = header_names([head[i] if i < len(head) else None for i in used], len(used))
            total = len(body) + (sheet.count - len(sheet.rows) if stop == len(left) else 0)
            out.append(Table(sheet.name, names, n0, [[c[i] if i < len(c) else None for i in used] for _, c in body], [n for n, _ in body], used,
                             [" ".join(text(x) for x in c if x not in (None, "")) for _, c in left[:at]][-30:], tail[:30], total, sheet.hidden, twice))
        left = left[stop:]
    return out


def tables(path: Path, keep: int = 250_000) -> list[Table]:
    return [t for s in read(path, keep) for t in find_tables(s)]
