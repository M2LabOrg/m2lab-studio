"""Universal, deterministic extraction for any file dropped in the inbox.

``extract_file`` sniffs the real type (magic bytes beat extensions), reads the
content with a permissive-licence library, and runs the engineering parsers
on whatever text it finds. Every item it produces carries an evidence ID and
a location so findings and answers can cite it.

The output is a plain JSON-able dict (it is stored in LangGraph checkpoints).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

from .. import personal, sheets
from . import odt, parsers, receipts

TEXT_CHUNK_CHARS = 900
MAX_TEXT_CHARS = 400_000  # per file, guards memory on huge text files
MAX_SHEET_ROWS = 50_000   # rows of one sheet that are read
TEXT_ROWS = 300           # rows of one sheet that a model can read as text


SCAN_NAME = re.compile(r"^(receipt|book|note|document)--([a-z0-9-]{1,60})--", re.I)


def scan_info(rel_path: str) -> dict:
    """What the phone scanner said about a file, from its name: ``receipt--lisbon-trip--20261212-0841.jpg``.

    A folder of receipts dropped on the computer (``Lisbon trip/…``) groups by its folder name instead.
    """
    parts = str(rel_path).replace("\\", "/").split("/")
    m = SCAN_NAME.match(parts[-1])
    if m:
        return {"kind": m.group(1).lower(), "group": m.group(2).lower()}
    folders = [p for p in parts[:-1] if p.lower() not in {"receipts", "recibos", "scans", "inbox"}]
    if folders:
        return {"group": re.sub(r"[^a-z0-9]+", "-", folders[0].lower()).strip("-")[:60], "group_name": folders[0][:80]}
    return {}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sniff_kind(path: Path) -> str:
    """Return pdf | dxf | image | spreadsheet | csv | word | text | cad3d | binary."""
    ext = path.suffix.lower()
    with open(path, "rb") as fh:
        head = fh.read(2048)
    if head.startswith(b"%PDF"):
        return "pdf"
    if head[:8] == b"\x89PNG\r\n\x1a\n" or head[:3] == b"\xff\xd8\xff" or head[:4] in (b"II*\x00", b"MM\x00*") \
            or head[:2] == b"BM" or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head[:4] == b"PK\x03\x04":
        if ext in sheets.EXCEL | sheets.ODS:
            return "spreadsheet"
        if ext in {".docx", ".odt"}:
            return "word"
        return "binary"  # other zip containers are not opened (zip-bomb safety)
    if ext in {".step", ".stp", ".iges", ".igs"}:
        return "cad3d"
    if b"\x00" in head:
        return "binary"
    if ext == ".dxf" or (b"SECTION" in head and b"HEADER" in head):
        return "dxf"
    if ext in {".csv", ".tsv"}:
        return "csv"
    return "text"


class _Builder:
    def __init__(self, file_id: str):
        self.fid = file_id
        self.counters: dict[str, int] = {}
        self.evidence: list[dict] = []

    def new_id(self, prefix: str) -> str:
        n = self.counters.get(prefix, 0) + 1
        self.counters[prefix] = n
        return f"{self.fid}:{prefix}{n}"

    def add_text(self, text: str, loc: str) -> None:
        text = text.strip()
        if not text:
            return
        for i in range(0, len(text), TEXT_CHUNK_CHARS):
            self.evidence.append({"id": self.new_id("T"), "kind": "text", "text": text[i:i + TEXT_CHUNK_CHARS], "loc": loc})

    def add_rows(self, rows: list[str], loc: str) -> None:
        """Rows of a table, never cut inside a row, so a label stays with its value."""
        block: list[str] = []
        for row in [r for r in rows if r.strip()]:
            if block and sum(len(x) + 1 for x in block) + len(row) > TEXT_CHUNK_CHARS:
                self.add_text("\n".join(block), loc)
                block = []
            block.append(row)
        self.add_text("\n".join(block), loc)


def extract_file(path: Path, file_id: str, out_dir: Path, rel_path: str | None = None,
                 render_previews: bool = True) -> dict:
    """Extract one file. ``out_dir`` receives preview images."""
    path = Path(path)
    kind = sniff_kind(path)
    b = _Builder(file_id)
    lines: list[tuple[str, str]] = []
    tables: list[dict] = []
    previews: list[str] = []
    metadata: dict = {}
    warnings: list[str] = []
    page_count = None
    dxf_dims: list[dict] = []
    ocr_lines: list[dict] = []  # text read from page images, with boxes (scans and photos)

    try:
        if kind == "pdf":
            page_count, lines, metadata = _read_pdf(path, b, warnings, tables)
            if render_previews:
                previews = _render_pdf_previews(path, file_id, out_dir, warnings)
            if not lines:  # a scan: read the page images
                lines, ocr_lines = _ocr_pages([out_dir / p for p in previews], b, warnings)
                if lines:
                    warnings[:] = [w for w in warnings if not w.startswith("No text layer found")]
        elif kind == "dxf":
            lines, dxf_dims, metadata = _read_dxf(path, b, warnings)
            if render_previews:
                previews = _render_dxf_preview(path, file_id, out_dir, warnings)
        elif kind in {"spreadsheet", "csv"}:
            lines, tables = _read_sheets(path, b, warnings)
        elif kind == "word":
            lines, tables = _read_odt(path, b, warnings) if path.suffix.lower() == ".odt" else _read_docx(path, b)
        elif kind == "image":
            metadata = _image_meta(path)
            previews = _copy_image_preview(path, file_id, out_dir, warnings)
            b.evidence.append({"id": b.new_id("I"), "kind": "image", "loc": "page 1",
                               "text": f"Image {path.name}, {metadata.get('width', '?')} x {metadata.get('height', '?')} px"})
            lines, ocr_lines = _ocr_pages([path], b, warnings)
            if not lines:
                warnings.append("Image file: text is read by the agent's vision model when one is connected.")
        elif kind in {"text"}:
            lines = _read_text(path, b)
        elif kind == "cad3d":
            lines = _read_text(path, b, max_lines=400)
            warnings.append("3D CAD exchange file: only the header metadata is read.")
        else:
            warnings.append("Binary file type is not opened, only its name and size are recorded.")
    except Exception as exc:  # a broken file must not stop the inbox
        warnings.append(f"Could not read the file fully: {type(exc).__name__}: {exc}")

    full_text = "\n".join(t for t, _ in lines)
    tb_raw = parsers.parse_title_block(lines, loose=kind in {"pdf", "dxf"}) if kind in {"pdf", "dxf", "text", "image"} else {}
    dims = parsers.parse_dimensions(lines) + dxf_dims
    bom = parsers.parse_bom(lines)
    revs = parsers.parse_revisions(lines)
    notes = parsers.parse_notes(lines)

    # Spreadsheet/CSV/Word tables can be a BOM too. A sheet whose last column is the quantity also reads
    # as BOM lines in the plain text, so keep a text line only if the table didn't already give it.
    table_bom = [r for t in tables for r in _bom_from_table(t)]
    if table_bom:
        seen = {(str(r.get("item")), r.get("part_number"), r.get("qty")) for r in table_bom}
        bom = [r for r in bom if (str(r.get("item")), r.get("part_number"), r.get("qty")) not in seen] + table_bom

    # receipts: merchant, date, total, currency, tax ... replace the drawing title block when it is clearly one
    receipt = receipts.parse_receipt(lines, ocr_lines) if kind in {"image", "pdf", "text"} and lines else {"score": 0, "fields": {}}
    said = scan_info(rel_path or path.name).get("kind")
    # a drawing with a "TOTAL WEIGHT" is not a receipt; book pages the person called book pages are not either
    is_receipt = said == "receipt" or said is None and receipt["score"] >= 0.6 and len(tb_raw) < 3
    if is_receipt:
        tb_raw = {}

    title_block = {}
    for field, v in tb_raw.items():
        eid = b.new_id("TB")
        title_block[field] = {"value": v["value"], "evidence": eid, "loc": v["loc"]}
        b.evidence.append({"id": eid, "kind": "title_block", "text": f"{field}: {v['value']}  ({v['line']})", "loc": v["loc"]})

    def tag(rows: list[dict], prefix: str, kind_name: str, fmt) -> list[dict]:
        out = []
        for r in rows:
            r = dict(r)
            r["id"] = b.new_id(prefix)
            b.evidence.append({"id": r["id"], "kind": kind_name, "text": fmt(r), "loc": r.get("loc", "")})
            out.append(r)
        return out

    dims = tag(dims, "D", "dimension", lambda r: f"{r['type']} {r['text']}")
    bom = tag(bom, "B", "bom_row", lambda r: f"item {r.get('item')} {r.get('part_number')} {r.get('description')} qty {r.get('qty')}")
    revs = tag(revs, "R", "revision", lambda r: f"rev {r['rev']} {r['description']} {r['date']}")
    notes = tag(notes, "N", "note", lambda r: f"{r['number']}. {r['text']}")
    for t in tables:
        t["id"] = b.new_id("X")
        t["profile"], t["duplicate_rows"] = _profile(t)
        cols = ", ".join(f"{c} ({p['type']}, {int(p['filled'] * 100)}% filled)" for c, p in list(t["profile"].items())[:30])
        ev = {"id": t["id"], "kind": "table", "loc": t["loc"],
              "text": f"Table {t['name']}: {t['row_count']} rows. Columns: {cols}"}
        if t.get("label"):
            ev.update(label=t["label"], box=t["box"], page=t["box"]["page"])
        b.evidence.append(ev)

    receipt_fields = {}
    for field, v in receipt["fields"].items():
        eid = b.new_id("RC")
        receipt_fields[field] = {"value": v["value"], "evidence": eid, "loc": v["loc"], "confidence": v["confidence"]}
        ev = {"id": eid, "kind": "receipt_field", "text": f"{field}: {v['value']}  ({v['line']})", "loc": v["loc"]}
        if v.get("box"):
            ev["box"] = v["box"]
            receipt_fields[field]["box"] = v["box"]
        b.evidence.append(ev)
    if is_receipt:
        title_block = receipt_fields

    if kind == "pdf" and not ocr_lines:
        _locate_boxes(path, b.evidence, title_block, warnings)

    label_evidence(b.evidence)

    entities = parsers.find_entities(full_text)
    for row in bom:
        if row.get("part_number") and row["part_number"] not in entities["part_numbers"]:
            entities["part_numbers"].append(row["part_number"])
    if title_block.get("material"):
        entities["materials"] = list(dict.fromkeys([title_block["material"]["value"]] + entities["materials"]))

    words = len(full_text.split())
    score = parsers.drawing_score(tb_raw, dims, full_text, words) if kind in {"pdf", "dxf", "image", "text"} else 0.0
    if kind == "dxf":
        score = max(score, 0.6)

    return {
        "file_id": file_id,
        "name": path.name,
        "path": str(path),
        "rel_path": rel_path or path.name,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "ext": path.suffix.lower(),
        "kind": kind,
        "page_count": page_count,
        "evidence": b.evidence,
        "title_block": title_block,
        "dimensions": dims,
        "bom": bom,
        "revisions": revs,
        "notes": notes,
        "tables": tables,
        "entities": entities,
        "previews": previews,
        "metadata": metadata,
        "signals": {"drawing_score": score, "words": words, "lines": len(lines), "receipt_score": receipt["score"],
                    "ocr": bool(ocr_lines)},
        "receipt": receipt_fields,
        "scan": scan_info(rel_path or path.name),
        "warnings": warnings,
    }


# ── readable places ────────────────────────────────────────────────────────
_KIND_NAMES = {"title_block": "Title block", "dimension": "Dimension", "bom_row": "Parts list", "revision": "Revision",
               "note": "Note", "table": "Table", "receipt_field": "Receipt", "image": "Image"}


def _place(loc: str) -> tuple[int | None, str]:
    """'page 3' → (3, 'Page 3'); 'sheet Costs, row 4' → (None, 'Sheet Costs · Row 4')."""
    loc = (loc or "").strip()
    m = re.match(r"page (\d+)", loc, re.I)
    if m:
        return int(m.group(1)), f"Page {m.group(1)}"
    parts = [p.strip() for p in re.split(r",\s*|\s*\(", loc.rstrip(")")) if p.strip()]
    return None, " · ".join(p[:1].upper() + p[1:] for p in parts) or "Source"


def evidence_label(e: dict) -> str:
    """A short place people can read: "Page 3 · Box 1", "Sheet Costs · Row 4", "Page 1 · Title block: material"."""
    if e.get("label"):
        return e["label"]
    _, where = _place(e.get("loc", ""))
    kind = e.get("kind", "")
    text = str(e.get("text", ""))
    if kind in ("title_block", "receipt_field"):
        field = text.split(":", 1)[0].replace("_", " ")
        return f"{where} · {_KIND_NAMES[kind]}: {field}"
    if kind == "note":
        m = re.match(r"(\w+)\.", text)
        return f"{where} · Note {m.group(1)}" if m else f"{where} · Note"
    if kind == "revision":
        m = re.match(r"rev (\S+)", text)
        return f"{where} · Revision {m.group(1)}" if m else f"{where} · Revision"
    if kind == "bom_row":
        m = re.match(r"item (\S+)", text)
        return f"{where} · Parts list item {m.group(1)}" if m and m.group(1) != "None" else f"{where} · Parts list"
    if kind == "dimension":
        return f"{where} · Dimension {text.split(' ', 1)[-1][:24]}"
    if kind in _KIND_NAMES:
        return f"{where} · {_KIND_NAMES[kind]}" if _KIND_NAMES[kind] not in where else where
    return where


def label_evidence(evidence: list[dict]) -> None:
    for e in evidence:
        e["label"] = evidence_label(e)
        if "page" not in e:
            page, _ = _place(e.get("loc", ""))
            if page:
                e["page"] = page
            elif e.get("box"):
                e["page"] = e["box"].get("page")


# ── readers ─────────────────────────────────────────────────────────────────
def _read_pdf(path: Path, b: _Builder, warnings: list[str], tables: list[dict] | None = None):
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            warnings.append("PDF is encrypted; only metadata could be read.")
            return len(reader.pages), [], {}
    # Lines for the rule-based parsers (title blocks, dimensions, notes) keep pypdf's layout mode: on a drawing,
    # one printed row ("MATERIAL: AISI 304   SCALE 1:2") stays one line.
    lines: list[tuple[str, str]] = []
    page_texts: list[str] = []
    total = 0
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text(extraction_mode="layout") or ""
        except Exception:
            text = page.extract_text() or ""
        total += len(text)
        if total > MAX_TEXT_CHARS:
            warnings.append("Text truncated: file is very large.")
            break
        page_texts.append(text)
        loc = f"page {i}"
        for ln in text.splitlines():
            if ln.strip():
                lines.append((ln.rstrip(), loc))
    meta = {}
    try:
        info = reader.metadata or {}
        meta = {k.strip("/"): str(v)[:200] for k, v in info.items()}
    except Exception:
        pass
    # The text people and the agent read comes from the layout reader: columns in order, headings, boxes,
    # captions, tables and equations, each with a page, a box and a readable label.
    layout = None
    if lines:
        try:
            from .pdf_layout import read_layout

            layout = read_layout(path)
        except Exception as exc:  # never lose the file over the layout reader: fall back to plain text
            warnings.append(f"Layout reading failed ({type(exc).__name__}); plain text was used.")
    if layout and layout["blocks"]:
        _layout_evidence(layout, b, tables if tables is not None else [])
        for i, text in enumerate(page_texts[layout["read_pages"]:], start=layout["read_pages"] + 1):
            b.add_text(re.sub(r"[ \t]{2,}", "  ", text), f"page {i}")  # past the layout reader's page limit
        if layout["unreadable_pages"]:
            read = _ocr_pdf_pages(path, layout["unreadable_pages"], b, lines)
            missing = [p for p in layout["unreadable_pages"] if p not in read]
            if read:
                warnings.append(f"Page{'s' if len(read) > 1 else ''} {_page_list(read)} had no usable text layer and "
                                "{} read with OCR; check important values against the page.".format("were" if len(read) > 1 else "was"))
            if missing:
                warnings.append(f"Page{'s' if len(missing) > 1 else ''} {_page_list(missing)} had no usable text layer. "
                                "The vision model can read the page images.")
        warnings.extend(layout["notes"])
        if layout["outline"]:
            meta["outline"] = [f"page {h['page']}: {h['title'][:80]}" for h in layout["outline"][:80]]
    else:
        for i, text in enumerate(page_texts, start=1):
            b.add_text(re.sub(r"[ \t]{2,}", "  ", text), f"page {i}")
    if not lines:
        warnings.append("No text layer found (scanned drawing?). The vision model will read the page images.")
    return len(reader.pages), lines, meta


EVIDENCE_CHARS = 1200


def _page_list(pages: list[int]) -> str:
    return ", ".join(map(str, pages[:8])) + ("…" if len(pages) > 8 else "")


def _ocr_pdf_pages(path: Path, pages: list[int], b: _Builder, lines: list, max_pages: int = 30) -> list[int]:
    """Read pages whose fonts have no character map with local OCR (when the scan extra is installed)."""
    from .. import scan

    if not scan.ocr_available():
        return []
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    done = []
    pdf = pdfium.PdfDocument(str(path))
    try:
        for pno in pages[:max_pages]:
            page = pdf[pno - 1]
            w, h = page.get_size()
            img = page.render(scale=min(3.0, 2200 / max(w, h))).to_pil()
            found = scan.ocr_image(img)
            if not found:
                continue
            # drop this page's unusable layout-mode lines, keep the OCR lines for the parsers
            lines[:] = [ln for ln in lines if ln[1] != f"page {pno}"] + [(x["text"], f"page {pno}") for x in found]
            block, top = [], None
            for x in found:
                block.append(x["text"])
                top = x["box"] if top is None else top
            text = re.sub(r"([a-z])-\n([a-z])", r"\1\2", "\n".join(block))
            for i in range(0, len(text), EVIDENCE_CHARS):
                b.evidence.append({"id": b.new_id("T"), "kind": "text", "role": "ocr", "text": text[i:i + EVIDENCE_CHARS],
                                   "loc": f"page {pno}", "page": pno, "label": f"Page {pno} · Text (read with OCR)"})
            done.append(pno)
    finally:
        pdf.close()
    return done


def _frac_box(bbox: tuple, page: int, size: tuple) -> dict:
    w, h = size
    x0, top, x1, bottom = bbox
    return {"page": page, "x": round(max(0.0, x0 / w), 4), "y": round(max(0.0, top / h), 4),
            "w": round(min(1.0, (x1 - x0) / w), 4), "h": round(min(1.0, (bottom - top) / h), 4)}


def _layout_evidence(layout: dict, b: _Builder, tables: list[dict]) -> None:
    """One evidence entry per block (short paragraphs of the same place merged), each with page, box and label."""
    sizes = layout["sizes"]
    pending: dict | None = None

    def flush():
        nonlocal pending
        if pending:
            b.evidence.append(pending)
            pending = None

    for blk in layout["blocks"]:
        box = _frac_box(blk.bbox, blk.page, sizes[blk.page])
        if blk.role == "table" and blk.rows:
            flush()
            cols = blk.rows[0]
            name = blk.label.split(" · ", 1)[-1]
            tables.append({"name": name, "columns": cols, "rows": blk.rows[1:200], "row_count": len(blk.rows) - 1,
                           "loc": f"page {blk.page}", "label": blk.label, "box": box})
        text = blk.text
        if blk.role == "equation":
            text = f"[equation{' (' + blk.number + ')' if blk.number else ''}] {text}"
        elif blk.role in ("heading", "title"):
            text = f"[{blk.role}] {text}"
        elif blk.role == "caption":
            text = f"[caption] {text}"
        elif blk.role == "table":
            text = f"[table] {text}"
        if pending and blk.role == "paragraph" and pending["role"] == "paragraph" and pending["label"] == blk.label \
                and pending["page"] == blk.page and len(pending["text"]) + len(text) < EVIDENCE_CHARS:
            pending["text"] += "\n\n" + text
            pb = pending["box"]
            x0, y0 = min(pb["x"], box["x"]), min(pb["y"], box["y"])
            x1, y1 = max(pb["x"] + pb["w"], box["x"] + box["w"]), max(pb["y"] + pb["h"], box["y"] + box["h"])
            pending["box"] = {"page": blk.page, "x": x0, "y": y0, "w": round(x1 - x0, 4), "h": round(y1 - y0, 4)}
            continue
        flush()
        parts = [text]
        if len(text) > EVIDENCE_CHARS * 1.5:  # long paragraphs: split at sentence ends
            parts, cur = [], ""
            for sent in re.split(r"(?<=[.!?])\s+", text):
                if cur and len(cur) + len(sent) > EVIDENCE_CHARS:
                    parts.append(cur)
                    cur = sent
                else:
                    cur = (cur + " " + sent).strip()
            if cur:
                parts.append(cur)
        for i, part in enumerate(parts):
            ev = {"id": b.new_id("T"), "kind": "text", "role": blk.role, "text": part, "loc": f"page {blk.page}",
                  "page": blk.page, "label": blk.label, "box": box}
            if blk.role == "paragraph" and i == len(parts) - 1:
                pending = ev
            else:
                b.evidence.append(ev)
    flush()


_PAGE_RE = re.compile(r"page\s+(\d+)", re.I)


def _box_needles(e: dict) -> list[str]:
    """Texts to look for on the page for one evidence entry, most specific first."""
    text = str(e.get("text", ""))
    out: list[str] = []
    if e["kind"] == "title_block":
        value, _, line = text.split(": ", 1)[-1].partition("  (")
        value = value.strip()
        m = re.search(r"([A-Za-z][A-Za-z .]{0,20}?):?\s*" + re.escape(value), line) if value else None
        if m and m.group(1).strip():
            out.append(f"{m.group(1).strip()}: {value}")
            out.append(f"{m.group(1).strip()} {value}")
        out.append(value)
    elif e["kind"] == "note":
        out.append(text.split(". ", 1)[-1][:40])
    elif e["kind"] == "dimension":
        out.append(text.split(" ", 1)[-1])
    elif e["kind"] == "bom_row":
        m = re.search(r"item \S+ (\S+)", text)
        out.append(m.group(1) if m else "")
    elif e["kind"] == "revision":
        out.append(text.split(" ", 2)[-1][:40])
    return [t.strip() for t in out if len(t.strip()) >= 2 and t.strip().lower() not in {"none", "null"}]


def _locate_boxes(path: Path, evidence: list[dict], title_block: dict, warnings: list[str], max_pages: int = 50) -> None:
    """Find where each picked-out value sits on its PDF page, so the review studio can draw a box on it.

    Boxes are fractions of the page (0..1, origin top-left), so they work at any preview scale or zoom.
    Values that are not found (or found more than 3 times, so ambiguous) get no box.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return
    try:
        pdf = pdfium.PdfDocument(str(path))
    except Exception:
        return
    pages: dict[int, tuple] = {}
    try:
        n = min(len(pdf), max_pages)
        for e in evidence:
            needles = _box_needles(e)
            if not needles:
                continue
            m = _PAGE_RE.search(str(e.get("loc", "")))
            order = [int(m.group(1)) - 1] if m and int(m.group(1)) - 1 < n else list(range(n))
            # a repeated dimension or note is the same thing wherever it is; a title block value must be unique
            limit = 3 if e["kind"] in {"dimension", "note"} else 1
            box = None
            for needle in needles:
                for pi in order:
                    if pi not in pages:
                        pg = pdf[pi]
                        pages[pi] = (pg, pg.get_textpage(), *pg.get_size())
                    _, tp, w, h = pages[pi]
                    searcher = tp.search(needle, match_case=False)
                    hits = []
                    while len(hits) <= limit:
                        hit = searcher.get_next()
                        if not hit:
                            break
                        hits.append(hit)
                    searcher.close()
                    if not hits or len(hits) > limit:
                        continue
                    idx, count = hits[0]
                    rects = [tp.get_rect(i) for i in range(tp.count_rects(idx, count))]
                    if not rects:
                        continue
                    left = min(r[0] for r in rects); right = max(r[2] for r in rects)
                    bottom = min(r[1] for r in rects); top = max(r[3] for r in rects)
                    box = {"page": pi + 1, "x": round(max(0.0, left / w), 4), "y": round(max(0.0, 1 - top / h), 4),
                           "w": round(min(1.0, (right - left) / w), 4), "h": round(min(1.0, (top - bottom) / h), 4)}
                    break
                if box:
                    e["box"] = box
                    break
    except Exception as exc:  # boxes are a nicety: never fail extraction for them
        warnings.append(f"Could not locate values on the page: {type(exc).__name__}")
    finally:
        for _, tp, *_ in pages.values():
            tp.close()
        pdf.close()
    by_id = {e["id"]: e for e in evidence}
    for item in title_block.values():
        box = by_id.get(item.get("evidence"), {}).get("box")
        if box:
            item["box"] = box


def _render_pdf_previews(path: Path, fid: str, out_dir: Path, warnings: list[str], max_pages: int = 30) -> list[str]:
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    out = []
    try:
        pdf = pdfium.PdfDocument(str(path))
        prev_dir = out_dir / "previews"
        prev_dir.mkdir(parents=True, exist_ok=True)
        for i in range(min(len(pdf), max_pages)):
            page = pdf[i]
            w, h = page.get_size()
            scale = min(2.0, 1600 / max(w, h))  # ~1600 px on the long side
            img = page.render(scale=scale).to_pil()
            name = f"{fid}-p{i + 1}.png".replace(":", "_")
            img.save(prev_dir / name, optimize=True)
            out.append(f"previews/{name}")
        pdf.close()
    except Exception as exc:
        warnings.append(f"Preview rendering failed: {exc}")
    return out


def _read_dxf(path: Path, b: _Builder, warnings: list[str]):
    import ezdxf

    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()
    lines: list[tuple[str, str]] = []
    dims: list[dict] = []
    layers: dict[str, int] = {}
    counts: dict[str, int] = {}
    for e in msp:
        t = e.dxftype()
        counts[t] = counts.get(t, 0) + 1
        layer = getattr(e.dxf, "layer", "0")
        layers[layer] = layers.get(layer, 0) + 1
        loc = f"layer {layer}"
        if t in ("TEXT", "MTEXT", "ATTRIB"):
            txt = e.plain_text() if t == "MTEXT" else e.dxf.text
            for ln in str(txt).splitlines():
                if ln.strip():
                    lines.append((ln.strip(), loc))
        elif t == "INSERT":
            for a in getattr(e, "attribs", []):
                tag_ = a.dxf.tag
                lines.append((f"{tag_}: {a.dxf.text}", f"block {e.dxf.name}"))
        elif t == "DIMENSION":
            try:
                meas = e.get_measurement()
                val = float(meas) if not hasattr(meas, "x") else None
            except Exception:
                val = None
            override = (e.dxf.get("text", "") or "").replace("<>", "")
            if val is not None:
                kind = {0: "linear", 1: "linear", 2: "angle", 3: "diameter", 4: "radius", 5: "angle"}.get(e.dimtype & 7, "linear")
                dims.append({"type": kind, "nominal": round(val, 4), "tolerance": override.strip() or None, "fit": None,
                             "pitch": None, "text": f"{val:g}{override}", "loc": f"{loc} (DIMENSION entity)"})
    units = {0: "unitless", 1: "inches", 4: "mm", 5: "cm", 6: "m"}.get(doc.header.get("$INSUNITS", 0), "unknown")
    meta = {"dxf_version": doc.dxfversion, "units": units, "layers": layers, "entity_counts": counts}
    b.add_text("\n".join(t for t, _ in lines), "model space")
    if units == "unitless":
        warnings.append("DXF has no drawing units set ($INSUNITS).")
    return lines, dims, meta


def _render_dxf_preview(path: Path, fid: str, out_dir: Path, warnings: list[str]) -> list[str]:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import ezdxf
        import matplotlib.pyplot as plt
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    except Exception:
        return []  # matplotlib is optional
    try:
        doc = ezdxf.readfile(str(path))
        fig = plt.figure(figsize=(12, 8.5))
        ax = fig.add_axes([0, 0, 1, 1])
        Frontend(RenderContext(doc), MatplotlibBackend(ax)).draw_layout(doc.modelspace(), finalize=True)
        prev_dir = out_dir / "previews"
        prev_dir.mkdir(parents=True, exist_ok=True)
        name = f"{fid}-p1.png".replace(":", "_")
        fig.savefig(prev_dir / name, dpi=130, facecolor="white")
        plt.close(fig)
        return [f"previews/{name}"]
    except Exception as exc:
        warnings.append(f"DXF preview failed: {exc}")
        return []


def _read_sheets(path: Path, b: _Builder, warnings: list[str]):
    """Tables from a spreadsheet or a CSV file. The column names can sit under a title."""
    lines, tables = [], []
    csv_file = path.suffix.lower() in sheets.TEXT
    for sheet in sheets.read(path, keep=MAX_SHEET_ROWS):
        where = (lambda n: f"row {n}") if csv_file else (lambda n, s=sheet.name: f"sheet {s}, row {n}")
        place = "table" if csv_file else f"sheet {sheet.name}"
        if sheet.truncated:
            warnings.append(f"{'The table' if csv_file else f'Sheet {sheet.name}'} has {sheet.count:,} rows: only the first {MAX_SHEET_ROWS:,} were read.")
        found = sheets.find_tables(sheet)
        said = {}  # row number: the row with its personal cells labelled
        for t in found:
            who = personal.columns(t.header, t.rows)
            made = [[sheets.text(c) for c in r] for r in t.rows]
            tables.append({"name": sheet.name, "columns": t.header, "rows": made[:200], "row_count": t.count, "loc": place,
                           "header_row": t.header_row, "personal": {t.header[i]: k for i, k in who.items()}})
            if who:
                said |= {n: personal.label(r, who) for n, r in zip(t.numbers[:TEXT_ROWS], made)}
            if t.count > TEXT_ROWS:
                b.add_text(_totals(t, made, who), f"{place}, all rows")
        plain = [(n, [sheets.text(c) for c in cells]) for n, cells in sheet.rows]
        lines += [("   ".join(c for c in cells if c), where(n)) for n, cells in plain[:5000]]
        b.add_rows([" | ".join(said.get(n, cells)) for n, cells in plain[:TEXT_ROWS]], place)
    return lines, tables


def _totals(t: sheets.Table, rows: list[list[str]], who: dict[int, str]) -> str:
    """What a long table holds, from every row that was read, because the model is only given the first ones."""
    out = [f"Worked out from {'all' if t.count == len(rows) else 'the first'} {len(rows):,} rows of this table:"]
    for i, name in enumerate(t.header[:40]):
        if i in who:
            continue
        vals = [r[i] for r in rows if r[i]]
        nums = [float(n) for v in vals if (n := sheets.number(v)) is not None]
        kinds = Counter(vals)
        if vals and len(nums) >= .9 * len(vals) and len(kinds) > 12:
            out.append(f"{name}: sum {sheets.text(round(sum(nums), 6))}, lowest {sheets.text(min(nums))}, highest {sheets.text(max(nums))}, {len(nums):,} numbers")
        elif 1 < len(kinds) <= 12:
            out.append(f"{name}: " + ", ".join(f"{v[:60]} {n:,} rows" for v, n in kinds.most_common()))
    return "\n".join(out)


def _read_docx(path: Path, b: _Builder):
    import docx

    with zipfile.ZipFile(path) as z:  # python-docx holds all of it in memory
        if sum(i.file_size for i in z.infolist()) > sheets.MAX_IN_MEMORY:
            raise ValueError("This Word file is too large when unpacked.")
        sheets.no_entities(z)
    d = docx.Document(str(path))
    return _document([p.text for p in d.paragraphs], [[[c.text.strip() for c in r.cells] for r in t.rows] for t in d.tables], b)


def _read_odt(path: Path, b: _Builder, warnings: list[str]):
    paragraphs, found, whole = odt.read(path, MAX_TEXT_CHARS, MAX_SHEET_ROWS)
    if not whole:
        warnings.append("This is a very long document: only the first part was read.")
    return _document(paragraphs, found, b)


def _document(paragraphs: list[str], found: list[list[list[str]]], b: _Builder):
    """The text and tables of a Word or OpenDocument file, each with its place."""
    lines, tables = [], []
    for i, p in enumerate(paragraphs, start=1):
        if p.strip():
            lines.append((p, f"paragraph {i}"))
    b.add_text("\n".join(t for t, _ in lines), "body")
    for t_i, rows in enumerate(found, start=1):
        if rows:
            who = personal.columns(rows[0], rows[1:])
            tables.append({"name": f"Table {t_i}", "columns": rows[0], "rows": rows[1:200],
                           "row_count": len(rows) - 1, "loc": f"table {t_i}", "personal": {rows[0][i]: k for i, k in who.items()}})
            for r_i, r in enumerate(rows, start=1):
                lines.append(("   ".join(r), f"table {t_i}, row {r_i}"))
            b.add_rows([" | ".join(r if n == 0 else personal.label(r, who)) for n, r in enumerate(rows)], f"table {t_i}")
    return lines, tables


def _read_text(path: Path, b: _Builder, max_lines: int = 20000):
    raw = path.read_text(errors="replace")[:MAX_TEXT_CHARS]
    if path.suffix.lower() == ".json":
        try:
            raw = json.dumps(json.loads(raw), indent=1)[:MAX_TEXT_CHARS]
        except json.JSONDecodeError:
            pass
    lines = [(ln, f"line {i}") for i, ln in enumerate(raw.splitlines()[:max_lines], start=1) if ln.strip()]
    # cite text chunks by line range
    block: list[str] = []
    start = 1
    for i, ln in enumerate(raw.splitlines()[:max_lines], start=1):
        block.append(ln)
        if sum(len(x) for x in block) > TEXT_CHUNK_CHARS:
            b.add_text("\n".join(block), f"lines {start}-{i}")
            block, start = [], i + 1
    if block:
        b.add_text("\n".join(block), f"lines {start}-{start + len(block) - 1}")
    return lines


def _ocr_pages(images: list[Path], b: _Builder, warnings: list[str], max_pages: int = 30):
    """Read the text of page images (photos, scans) with local OCR. Lines keep their box on the page."""
    from .. import scan

    if not images or not scan.ocr_available():
        return [], []
    lines: list[tuple[str, str]] = []
    ocr_lines: list[dict] = []
    for i, img in enumerate(images[:max_pages], start=1):
        try:
            found = scan.ocr_image(img)
        except Exception as exc:
            warnings.append(f"Could not read the text on page {i}: {type(exc).__name__}")
            continue
        loc = f"page {i}"
        block: list[str] = []
        for ln in found:
            ln["page"] = i
            lines.append((ln["text"], loc))
            ocr_lines.append(ln)
            block.append(ln["text"])
        b.add_text("\n".join(block), loc)
    if lines:
        warnings.append(f"Text was read from the page image{'s' if len(images) > 1 else ''} with OCR; "
                        "check important values against the image.")
    return lines, ocr_lines


def _image_meta(path: Path) -> dict:
    try:
        from PIL import Image

        with Image.open(path) as im:
            return {"width": im.width, "height": im.height, "mode": im.mode, "format": im.format}
    except Exception:
        return {}


def _copy_image_preview(path: Path, fid: str, out_dir: Path, warnings: list[str]) -> list[str]:
    try:
        from PIL import Image

        Image.MAX_IMAGE_PIXELS = 120_000_000  # decompression-bomb guard
        prev_dir = out_dir / "previews"
        prev_dir.mkdir(parents=True, exist_ok=True)
        name = f"{fid}-p1.png".replace(":", "_")
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((1600, 1600))
            im.save(prev_dir / name)
        return [f"previews/{name}"]
    except Exception as exc:
        warnings.append(f"Image preview failed: {exc}")
        return []


def _profile(t: dict) -> tuple[dict, int]:
    """Column profile: inferred type, fill ratio, min/max for numbers."""
    cols = [str(c).strip() or f"col{i + 1}" for i, c in enumerate(t.get("columns", []))]
    rows = t.get("rows", [])
    prof: dict[str, dict] = {}
    for i, c in enumerate(cols[:60]):
        vals = [r[i] for r in rows if i < len(r) and str(r[i]).strip() != ""]
        nums = []
        for v in vals:
            try:
                nums.append(float(str(v).replace(",", "")))
            except ValueError:
                pass
        filled = round(len(vals) / len(rows), 2) if rows else 0
        typ = "number" if vals and len(nums) == len(vals) else ("text" if vals else "empty")
        p = {"type": typ, "filled": filled, "distinct": len(set(map(str, vals)))}
        if nums:
            p.update({"min": min(nums), "max": max(nums)})
        p["mixed_types"] = bool(vals) and 0.6 <= len(nums) / len(vals) < 1
        prof[c] = p
    seen, dups = set(), 0
    for r in rows:
        k = tuple(r)
        if k in seen:
            dups += 1
        seen.add(k)
    return prof, dups


_BOM_COLS = {
    "item": re.compile(r"(?i)^(item|pos\.?|position|no\.?|#)$"),
    "part_number": re.compile(r"(?i)(part\s*(no|number|#)|p/n|article|drawing\s*no|dwg|code|sku)"),
    "description": re.compile(r"(?i)(desc|name|title|designation)"),
    "material": re.compile(r"(?i)(material|matl)"),
    "qty": re.compile(r"(?i)^(qty|quantity|qte|pcs|count|amount)"),
}


def _bom_from_table(t: dict) -> list[dict]:
    cols = [str(c).strip() for c in t.get("columns", [])]
    mapping: dict[str, int] = {}
    for key, rx in _BOM_COLS.items():
        for i, c in enumerate(cols):
            if i not in mapping.values() and rx.search(c):
                mapping[key] = i
                break
    if "qty" not in mapping or not ({"part_number", "description"} & mapping.keys()):
        return []
    rows = []
    for r_i, r in enumerate(t.get("rows", []), start=2):
        def g(k):
            i = mapping.get(k)
            return r[i].strip() if i is not None and i < len(r) and r[i] is not None else None
        qty_raw = g("qty")
        try:
            qty = int(float(qty_raw)) if qty_raw not in (None, "") else None
        except (ValueError, OverflowError):  # "n/a", "inf", "1e999"
            qty = None
        if not (g("part_number") or g("description")):
            continue
        rows.append({"item": g("item"), "part_number": g("part_number"), "description": g("description"),
                     "material": g("material"), "qty": qty, "loc": f"{t['loc']}, row {r_i}"})
    return rows
