"""Read an OpenDocument text file (.odt): its paragraphs and tables, in the order of the page.

An .odt is a zip with XML inside. It is read as a stream with the standard library, so there is nothing to
install and nothing in it is run. Deleted text (tracked changes) and comments are not part of the document.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.parsers import expat

from .. import sheets

_NS = "urn:oasis:names:tc:opendocument:xmlns:"
_X, _T, _O = _NS + "text:1.0 ", _NS + "table:1.0 ", _NS + "office:1.0 "
_PARAGRAPH = {_X + "p", _X + "h"}
_CELL = {_T + "table-cell", _T + "covered-table-cell"}
_SKIP = {_X + "tracked-changes", _O + "annotation", _X + "note-citation"}


class _Full(Exception):
    """Enough was read."""


class _Reader:
    def __init__(self, max_chars: int, max_rows: int):
        self.paragraphs: list[str] = []
        self.tables: list[list[list[str]]] = []
        self.room, self.rows_left = max_chars, max_rows
        self.open: list[list[str]] = []  # the paragraph being read, and any note or text box inside it
        self.later: list[str] = []       # notes and text boxes, which follow the paragraph they are in
        self.skip = self.depth = 0       # inside something to leave out; inside how many tables
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.times = self.wide = 1       # how often this row or cell is repeated

    def start(self, tag: str, a: dict) -> None:
        if self.skip or tag in _SKIP:
            self.skip += 1
        elif tag in _PARAGRAPH:
            self.open.append([])
        elif tag in (_X + "s", _X + "tab", _X + "line-break"):
            self.data(" ")
        elif tag == _T + "table":
            self.depth += 1
            if self.depth == 1:
                self.tables.append([])
        elif self.depth == 1 and tag == _T + "table-row":
            self.row, self.times = [], _count(a, "number-rows-repeated")
        elif self.depth == 1 and tag in _CELL and self.row is not None:
            self.cell, self.wide = [], _count(a, "number-columns-repeated")

    def data(self, s: str) -> None:
        if not self.skip and self.open:
            self._take(len(s))
            self.open[-1].append(s)

    def end(self, tag: str) -> None:
        if self.skip:
            self.skip -= 1
        elif tag in _PARAGRAPH and self.open:
            text = " ".join("".join(self.open.pop()).split())
            if self.open:
                self.later.append(text)
                return
            found, self.later = [t for t in (text, *self.later) if t], []
            (self.paragraphs if self.cell is None else self.cell).extend(found)
        elif tag == _T + "table":
            self.depth -= 1
        elif self.depth == 1 and tag in _CELL and self.cell is not None:
            text, n = " ".join(self.cell), min(self.wide, sheets.MAX_COLS - len(self.row))
            self._take(len(text) * max(0, n - 1))
            self.row += [text] * n
            self.cell = None
        elif self.depth == 1 and tag == _T + "table-row" and self.row is not None:
            if any(self.row):
                n = min(self.times, self.rows_left)
                self._take(sum(map(len, self.row)) * max(0, n - 1))
                self.tables[-1] += [list(self.row) for _ in range(n)]
                self.rows_left -= n
                if not self.rows_left:
                    raise _Full
            self.row = None

    def _take(self, n: int) -> None:
        """A small file can say "repeat this" a million times, so what comes out is counted too."""
        self.room -= n
        if self.room < 0:
            raise _Full


def _count(a: dict, name: str) -> int:
    try:
        return max(1, int(a.get(_T + name, 1)))
    except ValueError:
        return 1


def read(path: Path, max_chars: int, max_rows: int) -> tuple[list[str], list[list[list[str]]], bool]:
    """The paragraphs, the tables (rows of cells), and whether all of the document was read."""
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > sheets.MAX_IN_MEMORY:
                raise ValueError("This document is too large when unpacked.")
            sheets.no_entities(z)
            r = _Reader(max_chars, max_rows)
            p = expat.ParserCreate(namespace_separator=" ")
            p.buffer_text = True
            p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = r.start, r.end, r.data
            whole = True
            with z.open("content.xml") as fh:
                try:
                    p.ParseFile(fh)
                except _Full:
                    whole = False
    except (zipfile.BadZipFile, KeyError, expat.ExpatError, EOFError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("This document could not be opened. It may be damaged or locked with a password.") from exc
    return r.paragraphs, [t for t in r.tables if t], whole
