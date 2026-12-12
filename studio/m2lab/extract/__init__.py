"""Universal, deterministic extraction for any file dropped in the inbox.

``extract_file`` sniffs the real type (magic bytes beat extensions), reads the
content with a permissive-licence library, and runs the engineering parsers
on whatever text it finds. Every item it produces carries an evidence ID and
a location so findings and answers can cite it.

The output is a plain JSON-able dict (it is stored in LangGraph checkpoints).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import Path

from . import parsers, receipts

TEXT_CHUNK_CHARS = 900
MAX_TEXT_CHARS = 400_000  # per file, guards memory on huge text files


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
        if ext in {".xlsx", ".xlsm"}:
            return "spreadsheet"
        if ext == ".docx":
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
            page_count, lines, metadata = _read_pdf(path, b, warnings)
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
        elif kind == "spreadsheet":
            lines, tables = _read_xlsx(path, b, warnings)
        elif kind == "csv":
            lines, tables = _read_csv(path, b)
        elif kind == "word":
            lines, tables = _read_docx(path, b)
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

    # Spreadsheet/CSV/Word tables can be a BOM too.
    for t in tables:
        bom.extend(_bom_from_table(t))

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
        b.evidence.append({"id": t["id"], "kind": "table", "loc": t["loc"],
                           "text": f"Table {t['name']}: {t['row_count']} rows. Columns: {cols}"})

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


# ── readers ─────────────────────────────────────────────────────────────────
def _read_pdf(path: Path, b: _Builder, warnings: list[str]):
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            warnings.append("PDF is encrypted; only metadata could be read.")
            return len(reader.pages), [], {}
    lines: list[tuple[str, str]] = []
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
        loc = f"page {i}"
        b.add_text(re.sub(r"[ \t]{2,}", "  ", text), loc)
        for ln in text.splitlines():
            if ln.strip():
                lines.append((ln.rstrip(), loc))
    meta = {}
    try:
        info = reader.metadata or {}
        meta = {k.strip("/"): str(v)[:200] for k, v in info.items()}
    except Exception:
        pass
    if not lines:
        warnings.append("No text layer found (scanned drawing?). The vision model will read the page images.")
    return len(reader.pages), lines, meta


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


def _read_xlsx(path: Path, b: _Builder, warnings: list[str]):
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    lines, tables = [], []
    for ws in wb.worksheets:
        rows = []
        for r_i, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if r_i > 5000:
                warnings.append(f"Sheet {ws.title}: only the first 5000 rows were read.")
                break
            cells = ["" if c is None else str(c) for c in row]
            if any(c.strip() for c in cells):
                rows.append(cells)
                lines.append(("   ".join(c for c in cells if c), f"sheet {ws.title}, row {r_i}"))
        if rows:
            tables.append({"name": ws.title, "columns": rows[0], "rows": rows[1:200], "row_count": len(rows) - 1,
                           "loc": f"sheet {ws.title}"})
            b.add_text("\n".join(" | ".join(r) for r in rows[:300]), f"sheet {ws.title}")
    wb.close()
    return lines, tables


def _read_csv(path: Path, b: _Builder):
    raw = path.read_text(errors="replace")[:MAX_TEXT_CHARS]
    dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    rows = [r for r in csv.reader(io.StringIO(raw), dialect=dialect) if any(c.strip() for c in r)]
    lines = [("   ".join(r), f"row {i + 1}") for i, r in enumerate(rows)]
    tables = [{"name": path.stem, "columns": rows[0] if rows else [], "rows": rows[1:200],
               "row_count": max(len(rows) - 1, 0), "loc": "table"}] if rows else []
    b.add_text("\n".join(" | ".join(r) for r in rows[:300]), "table")
    return lines, tables


def _read_docx(path: Path, b: _Builder):
    import docx

    d = docx.Document(str(path))
    lines, tables = [], []
    for i, p in enumerate(d.paragraphs, start=1):
        if p.text.strip():
            lines.append((p.text, f"paragraph {i}"))
    b.add_text("\n".join(t for t, _ in lines), "body")
    for t_i, t in enumerate(d.tables, start=1):
        rows = [[c.text.strip() for c in r.cells] for r in t.rows]
        if rows:
            tables.append({"name": f"Table {t_i}", "columns": rows[0], "rows": rows[1:200],
                           "row_count": len(rows) - 1, "loc": f"table {t_i}"})
            for r_i, r in enumerate(rows, start=1):
                lines.append(("   ".join(r), f"table {t_i}, row {r_i}"))
            b.add_text("\n".join(" | ".join(r) for r in rows), f"table {t_i}")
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
        except ValueError:
            qty = None
        if not (g("part_number") or g("description")):
            continue
        rows.append({"item": g("item"), "part_number": g("part_number"), "description": g("description"),
                     "material": g("material"), "qty": qty, "loc": f"{t['loc']}, row {r_i}"})
    return rows
