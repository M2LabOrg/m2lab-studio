"""Layout-aware reading of PDF text layers: columns, headings, boxes, captions, tables and equations.

The plain text layer of a PDF is a bag of glyphs with positions. Reading it line by line across the page
interleaves two-column articles, chops equations into loose subscripts and leaves ligatures, hyphens and
page furniture in the text. This module rebuilds the page from the glyphs instead:

* glyphs are grouped into rows, rows are split into segments at wide gaps, and a column gutter is found
  per page, so two-column regions are read left column first and full-width parts stay in place;
* segments are grouped into blocks (paragraphs, headings, captions, boxed text, tables, equations);
* display equations are rebuilt as linear, LaTeX-like text (``ln N_{t+1} = ln N_t + r - \\frac{σ_d^2}{2}
  + ∑_{i=1}^{2} β_i X_{i,t} + ε_t``) from glyph sizes and baselines, fraction bars and operator limits;
* ligatures are expanded, words hyphenated at line ends are joined, running headers, footers and page
  numbers are dropped;
* every block gets a page, a box (fractions of the page, origin top-left) and a readable label such as
  "Page 3 · Box 1", "Page 5 · Figure 5 caption" or "Page 2 · Methods", so people never see internal IDs.

Only permissively licensed libraries are used: pdfplumber and pdfminer.six (MIT). Everything runs offline.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

MAX_PAGES = 300

MATH_FONT = re.compile(r"(?i)(cmmi|cmsy|cmex|cmbsy|msam|msbm|eufm|rsfs|symbol|math|mtmi|mtsy|mtex|stix|"
                       r"esint|wasy|txmi|txsy|pxmi|pxsy|euler|mathpi|universal|mt extra|lucidanewmath)")
BOLD_FONT = re.compile(r"(?i)(bold|black|heavy|semibold|demi|-medi|medium|\.b$|cmbx)")
ITALIC_FONT = re.compile(r"(?i)(ital|oblique|cmti|cmmi|-it\b)")
BIG_OPS = set("∑∏∐∫∬∭∮⋃⋂⨁⨂⨀")
MATH_CHARS = set("=+−-×÷±∓·∗∘<>≤≥≠≈≡∼≃∝∞∂∇√∑∏∫∈∉⊂⊆∪∩→←↔⇒⇔∀∃^_|‖′″"
                 "αβγδεϵζηθϑικλμνξπϖρϱσςτυφϕχψωΓΔΘΛΞΠΣΥΦΨΩ")
CAPTION = re.compile(r"^(fig(?:ure)?|table|box|panel|chart|exhibit|scheme|plate)\.?\s*(\d+[a-z]?|[IVX]+)\b[.:\s]?", re.I)
NUMBERED_HEADING = re.compile(r"^(\d+(\.\d+){0,3}\.?|[IVX]+\.|[A-Z]\.)\s+\S")
EQ_TAG = re.compile(r"^\(\s*(\d+[a-z]?|[A-Z]\d*|\d+\.\d+)\s*\)$")
PAGE_NUMBER = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.I)
CID = re.compile(r"\(cid:\d+\)")
LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st",
             "ﬆ": "st", "­": "", " ": " ", " ": " ", " ": " ", " ": " "}


@dataclass
class Seg:
    """A horizontal run of glyphs on one row, with no wide gap inside."""
    chars: list
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    page: int
    text: str = ""
    math: float = 0.0
    bold: bool = False
    col: int = -1  # -1 spans the page, 0 left column, 1 right column
    box: int = -1  # index of the framed box it sits in

    @property
    def mid(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class Block:
    role: str  # paragraph | heading | caption | equation | table | title | figure_text
    segs: list = field(default_factory=list)
    text: str = ""
    page: int = 1
    bbox: tuple = (0, 0, 0, 0)
    label: str = ""
    number: str = ""  # caption number, equation tag
    box: int = -1
    rows: list | None = None  # table cells


ACCENTS = {"¨": "\u0308", "´": "\u0301", "`": "\u0300", "ˆ": "\u0302", "˜": "\u0303", "¸": "\u0327", "ˇ": "\u030c",
           "˚": "\u030a", "˘": "\u0306", "˝": "\u030b"}
SPACING_ACCENT = re.compile("([" + "".join(ACCENTS) + "])([A-Za-zıȷ])")


def clean_text(s: str) -> str:
    """Ligatures, soft hyphens, odd spaces, accents set as separate glyphs (na¨ıve → naïve)."""
    for a, b in LIGATURES.items():
        s = s.replace(a, b)
    s = SPACING_ACCENT.sub(lambda m: unicodedata.normalize("NFC", m.group(2).replace("ı", "i").replace("ȷ", "j") + ACCENTS[m.group(1)]), s)
    return "".join(unicodedata.normalize("NFKC", ch) if "ﬀ" <= ch <= "ﭏ" else ch for ch in s)


def _is_math_char(c: dict) -> bool:
    t = c["text"]
    return bool(MATH_FONT.search(c.get("fontname", ""))) or t in MATH_CHARS


# glyphs of TeX's big-operator font (cmex) that have no character mapping, by character code
CMEX = {80: "∑", 88: "∑", 81: "∏", 89: "∏", 82: "∫", 90: "∫", 83: "∮", 91: "∮", 0: "(", 1: ")", 16: "(", 17: ")",
        18: "(", 19: ")", 32: "(", 33: ")", 2: "[", 3: "]", 104: "[", 105: "]", 20: "[", 21: "]", 8: "{", 9: "}",
        110: "{", 111: "}", 26: "{", 27: "}", 112: "√", 113: "√", 114: "√", 115: "√", 116: "√", 12: "|", 13: "‖"}


def _bl(c: dict) -> float:
    """Where the glyph sits (its baseline), top-down like pdfplumber's ``top``."""
    return c.get("bl", c["bottom"])


def _font_base(name: str) -> str:
    return name.split("+", 1)[-1]


# ── glyphs → rows → segments ────────────────────────────────────────────────
def _rows(chars: list[dict]) -> list[list[dict]]:
    """Group glyphs into rows: a glyph joins the row whose vertical band it overlaps most."""
    rows: list[dict] = []
    for c in sorted(chars, key=lambda c: (round(c["bottom"], 1), c["x0"])):
        h = max(c["bottom"] - c["top"], 0.5)
        best, best_ov = None, 0.0
        for r in rows[-6:]:
            ov = min(r["bottom"], c["bottom"]) - max(r["top"], c["top"])
            ratio = ov / min(h, r["bottom"] - r["top"])
            if ratio > best_ov:
                best, best_ov = r, ratio
        if best is not None and best_ov >= 0.5:
            best["chars"].append(c)
            # the band follows the main text size, not super- and subscripts
            if h >= (best["bottom"] - best["top"]) * 0.9:
                best["top"] = min(best["top"], c["top"]) if h > (best["bottom"] - best["top"]) else best["top"]
                best["bottom"] = max(best["bottom"], c["bottom"]) if h > (best["bottom"] - best["top"]) else best["bottom"]
        else:
            rows.append({"top": c["top"], "bottom": c["bottom"], "chars": [c]})
    rows.sort(key=lambda r: r["top"])
    return [r["chars"] for r in rows]


def _dominant_size(chars: list[dict]) -> float:
    cnt = Counter(round(c["size"], 1) for c in chars if c["text"].strip())
    return cnt.most_common(1)[0][0] if cnt else 10.0


def _char_gutter(rows: list[list[dict]], width: float) -> float | None:
    """The x of the gap between two columns: a vertical strip that almost no row of text crosses."""
    spans = []  # per row: sorted (x0, x1) of its glyphs, and the row's text size
    for row in rows:
        body = sorted((c for c in row if c["text"].strip()), key=lambda c: c["x0"])
        if len(body) >= 4:
            spans.append(([(c["x0"], c["x1"]) for c in body], _dominant_size(body)))
    if len(spans) < 10:
        return None
    lo, hi = int(width * 0.3), int(width * 0.7)
    scores = []
    for x in range(lo, hi):
        cross = two = 0
        for xs, size in spans:
            l = [b for b in xs if b[1] <= x]
            r = [b for b in xs if b[0] >= x]
            if len(l) + len(r) < len(xs):
                cross += 1  # a glyph sits on x
            elif l and r and r[0][0] - max(b[1] for b in l) < 0.75 * size:
                cross += 1  # an ordinary word space at x: the row runs across
            elif len(l) >= 3 and len(r) >= 3:
                two += 1  # text on both sides with a wide gap at x: two columns
        scores.append((two - 2 * cross, two, cross))
    best = max(s[0] for s in scores)
    xs = [lo + i for i, sc in enumerate(scores) if sc[0] == best and sc[1] >= 6 and sc[1] >= sc[2]]
    if not xs:
        return None
    # the middle of the longest run of best positions
    runs, cur = [], [xs[0]]
    for x in xs[1:]:
        if x == cur[-1] + 1:
            cur.append(x)
        else:
            runs.append(cur)
            cur = [x]
    runs.append(cur)
    longest = max(runs, key=len)
    return (longest[0] + longest[-1]) / 2


def _segments(row: list[dict], page: int, gutter: float | None = None) -> list[Seg]:
    row = sorted(row, key=lambda c: c["x0"])
    size = _dominant_size(row)
    gap_split = max(1.6 * size, 10.0)
    out, cur = [], [row[0]]
    for c in row[1:]:
        prev_x1 = max(x["x1"] for x in cur[-3:])
        local = max(gap_split, 1.6 * max(c["size"], cur[-1]["size"]))
        if c["x0"] - prev_x1 > local or (gutter is not None and prev_x1 <= gutter <= c["x0"]):
            out.append(cur)
            cur = [c]
        else:
            cur.append(c)
    out.append(cur)
    segs = []
    for cs in out:
        body = [c for c in cs if c["text"].strip()]
        if not body:
            continue
        s = Seg(chars=cs, x0=min(c["x0"] for c in body), x1=max(c["x1"] for c in body),
                top=min(c["top"] for c in body), bottom=max(c["bottom"] for c in body),
                size=_dominant_size(body), page=page)
        s.math = sum(_is_math_char(c) for c in body) / len(body)
        main = [c for c in body if abs(c["size"] - s.size) < 0.6]
        s.bold = bool(main) and sum(bool(BOLD_FONT.search(_font_base(c.get("fontname", "")))) for c in main) / len(main) > 0.7
        s.text = _linear_text(cs, s.size)
        segs.append(s)
    return segs


def _linear_text(chars: list[dict], size: float, math_markup: bool = False) -> str:
    """Glyphs of one segment as text: spaces from gaps; sub- and superscripts marked in maths fonts."""
    chars = sorted(chars, key=lambda c: c["x0"])
    body = [c for c in chars if c["text"].strip() and abs(c["size"] - size) < 0.6]
    baseline = statistics.median(_bl(c) for c in body) if body else statistics.median(_bl(c) for c in chars)
    out: list[str] = []
    mode = ""  # "", "^", "_"
    prev = None
    for c in chars:
        t = c["text"]
        if not t.strip():
            if out and out[-1] != " ":
                out.append(" ")
            prev = c
            continue
        small = c["size"] < size * 0.85
        new_mode = ""
        if small and (math_markup or _is_math_char(c) or (prev is not None and (_is_math_char(prev) or mode))):
            if _bl(c) < baseline - size * 0.15:
                new_mode = "^"
            elif _bl(c) > baseline + size * 0.08:
                new_mode = "_"
        if prev is not None and (c["x0"] - prev["x1"]) > 0.17 * min(c["size"], prev["size"]) and (out and out[-1] != " "):
            if not (new_mode and mode == new_mode):
                if mode:
                    out.append("}")
                    mode = ""
                out.append(" ")
        if new_mode != mode:
            if mode:
                out.append("}")
            if new_mode:
                out.append(new_mode + "{")
            mode = new_mode
        out.append(t)
        prev = c
    if mode:
        out.append("}")
    s = "".join(out)
    s = re.sub(r"([_^])\{(.)\}", r"\1\2", s)  # x_{t} → x_t
    return clean_text(s).strip()


# ── maths: a display equation as linear, LaTeX-like text ───────────────────
def _space_operators(s: str) -> str:
    """Even spacing around = + − < > at the top level; none inside sub- and superscripts."""
    out, depth = [], 0
    for ch in s:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if depth == 0 and ch in "=+−<>≤≥≈∼":
            while out and out[-1] == " ":
                out.pop()
            out.append(f" {ch} ")
        elif depth == 0 and ch == " " and out and out[-1].endswith(" "):
            continue
        else:
            out.append(ch)
    return "".join(out)


def equation_text(chars: list[dict], rules: list[dict], nested: bool = False) -> str:
    """Rebuild a display equation from its glyphs: fractions, operator limits, sub- and superscripts."""
    chars = [c for c in chars if c["text"].strip()]
    if not chars:
        return ""
    size = max(c["size"] for c in chars if c["text"] not in BIG_OPS) if any(c["text"] not in BIG_OPS for c in chars) else chars[0]["size"]
    items = [dict(c) for c in chars]
    used: set[int] = set()
    tokens: list[dict] = []

    # fraction bars: thin horizontal rules with glyphs both above and below
    for r in sorted(rules, key=lambda r: r["x1"] - r["x0"]):
        w = r["x1"] - r["x0"]
        if w < size * 0.6:
            continue
        y = (r["top"] + r["bottom"]) / 2
        inside = [i for i, c in enumerate(items) if i not in used and c["x0"] >= r["x0"] - 1 and c["x1"] <= r["x1"] + 1
                  and abs((c["top"] + c["bottom"]) / 2 - y) < size * 1.6]
        num = [i for i in inside if items[i]["bottom"] <= y + 0.8]
        den = [i for i in inside if items[i]["top"] >= y - 0.8]
        if not num or not den:
            continue
        n_txt = equation_text([items[i] for i in num], [], True)
        d_txt = equation_text([items[i] for i in den], [], True)
        used.update(num + den)
        tokens.append({"x0": r["x0"], "x1": r["x1"], "text": f"\\frac{{{n_txt}}}{{{d_txt}}}", "top": y - size / 2,
                       "bottom": y + size / 2, "size": size, "fontname": "", "atom": True})

    # big operators with limits stacked above and below
    for i, c in enumerate(items):
        if i in used or c["text"] not in BIG_OPS:
            continue
        cx0, cx1 = c["x0"] - size * 0.8, c["x1"] + size * 0.8
        above = [j for j, d in enumerate(items) if j != i and j not in used and d["bottom"] <= c["top"] + 1.0
                 and cx0 <= (d["x0"] + d["x1"]) / 2 <= cx1 and c["top"] - d["bottom"] < size * 1.2]
        below = [j for j, d in enumerate(items) if j != i and j not in used and d["top"] >= c["bottom"] - 1.0
                 and cx0 <= (d["x0"] + d["x1"]) / 2 <= cx1 and d["top"] - c["bottom"] < size * 1.2]
        sub = equation_text([items[j] for j in below], [], True) if below else ""
        sup = equation_text([items[j] for j in above], [], True) if above else ""
        used.update(above + below + [i])
        tokens.append({"x0": c["x0"], "x1": c["x1"], "text": c["text"] + (f"_{{{sub}}}" if sub else "") + (f"^{{{sup}}}" if sup else ""),
                       "top": c["top"], "bottom": c["bottom"], "size": size, "fontname": "", "atom": True})

    rest = [c for i, c in enumerate(items) if i not in used]
    # accents set above a letter (hats, bars, tildes) belong to the letter below them
    accents = {"ˆ": "\\hat", "^": "\\hat", "¯": "\\bar", "˜": "\\tilde", "~": "\\tilde", "˙": "\\dot", "→": "\\vec"}
    keep = []
    for c in rest:
        if c["text"] in accents and c["size"] <= size * 1.05:
            cx = (c["x0"] + c["x1"]) / 2
            under = [d for d in rest if d is not c and d["text"] not in accents and d["x0"] - 1.5 <= cx <= d["x1"] + 1.5]
            if under:
                d = min(under, key=lambda d: abs((d["x0"] + d["x1"]) / 2 - cx))
                d["text"] = f"{accents[c['text']]}{{{d['text']}}}"
                continue
        keep.append(c)
    allc = keep + tokens
    if not allc:
        return ""
    main = [c for c in allc if not c.get("atom") and abs(c["size"] - size) < 0.6] or allc
    baseline = statistics.median(_bl(c) for c in main)
    out, mode, prev = [], "", None
    for c in sorted(allc, key=lambda c: (c["x0"], c["top"])):
        new_mode = ""
        if not c.get("atom") and c["size"] < size * 0.85:
            if _bl(c) < baseline - size * 0.15:
                new_mode = "^"
            elif _bl(c) > baseline + size * 0.08:
                new_mode = "_"
        if prev is not None and new_mode != mode and mode:
            out.append("}")
        if prev is not None and c["x0"] - prev["x1"] > 0.12 * size and not (new_mode and new_mode == mode):
            out.append(" ")
        if new_mode != mode and new_mode:
            out.append(new_mode + "{")
        mode = new_mode
        out.append(c["text"])
        prev = c
    if mode:
        out.append("}")
    s = "".join(out)
    s = re.sub(r"([_^])\{([^{}])\}", r"\1\2", s)
    s = re.sub(r"([_^][^{}\s])(?=[A-Za-z0-9\u0370-\u03ff\\])", r"\1 ", s)
    if not nested:
        s = _space_operators(s)
    else:
        s = re.sub(r"\s+", "", s) if len(s) < 12 else s
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+([,)])", r"\1", s)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"^\s*([−+=])\s*$", r"\1", s)
    return clean_text(s).strip()


# ── the page: columns, boxes, blocks ───────────────────────────────────────
def _framed_boxes(page, width: float, height: float) -> list[tuple]:
    """Rectangles drawn around text, such as a 'Box 1' in a magazine article (from rects or four rules)."""
    boxes = []
    for r in page.rects:
        w, h = r["x1"] - r["x0"], r["bottom"] - r["top"]
        if w > width * 0.2 and h > 30 and w < width * 0.98 and h < height * 0.9:
            boxes.append((r["x0"], r["top"], r["x1"], r["bottom"]))
    # boxes drawn as four separate lines (LaTeX framed, many layout tools)
    hl = [l for l in list(page.lines) + [r for r in page.rects if r["bottom"] - r["top"] < 1.5]
          if abs(l["top"] - l["bottom"]) < 1.5 and l["x1"] - l["x0"] > width * 0.2]
    vl = [l for l in list(page.lines) + [r for r in page.rects if r["x1"] - r["x0"] < 1.5]
          if abs(l["x0"] - l["x1"]) < 1.5 and l["bottom"] - l["top"] > 30]
    for a in hl:
        for b in hl:
            if b["top"] - a["top"] > 30 and abs(a["x0"] - b["x0"]) < 3 and abs(a["x1"] - b["x1"]) < 3:
                sides = [v for v in vl if abs(v["top"] - a["top"]) < 3 and abs(v["bottom"] - b["top"]) < 3]
                if len(sides) >= 2:
                    boxes.append((a["x0"], a["top"], a["x1"], b["top"]))
                    break
    uniq: list[tuple] = []
    for bx in sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])):
        if not any(abs(bx[0] - u[0]) < 3 and abs(bx[1] - u[1]) < 3 and abs(bx[2] - u[2]) < 3 and abs(bx[3] - u[3]) < 3 for u in uniq):
            uniq.append(bx)
    return uniq


def _inside(s: Seg, bx: tuple, pad: float = 2.0) -> bool:
    return s.x0 >= bx[0] - pad and s.x1 <= bx[2] + pad and s.top >= bx[1] - pad and s.bottom <= bx[3] + pad


def read_layout(path, max_pages: int = MAX_PAGES, max_chars: int = 400_000) -> dict:
    """Read a PDF into ordered, labelled blocks. Returns {"pages": n, "blocks": [...], "outline": [...], "notes": [...]}.

    Raises ImportError when pdfplumber is missing; callers fall back to the plain text layer.
    """
    import pdfplumber

    notes: list[str] = []
    pages_out: list[dict] = []
    unreadable: list[int] = []
    with pdfplumber.open(str(path)) as pdf:
        n_pages = len(pdf.pages)
        total = 0
        for pno, page in enumerate(pdf.pages[:max_pages], start=1):
            chars = [c for c in page.chars if c.get("upright", True)]
            if not chars:
                pages_out.append({"page": pno, "segs": [], "width": float(page.width), "height": float(page.height),
                                  "rules": [], "boxes": [], "tables": [], "images": []})
                continue
            cid = sum(1 for c in chars if CID.fullmatch(c["text"]) or not c["text"].isprintable())
            if cid > len(chars) * 0.3:
                # fonts without a character map (glyph names like /g18): the text layer is unusable on this page
                unreadable.append(pno)
                pages_out.append({"page": pno, "segs": [], "width": float(page.width), "height": float(page.height),
                                  "rules": [], "boxes": [], "tables": [], "images": []})
                continue
            if cid > len(chars) * 0.05:
                notes.append(f"Page {pno}: some glyphs have no character mapping, so parts of the text could not be read.")
            for c in chars:
                m = c.get("matrix")
                if m:
                    c["bl"] = float(c["bottom"]) + float(c["y0"]) - float(m[5])
                if CID.fullmatch(c["text"]):
                    code = int(c["text"][5:-1])
                    c["text"] = CMEX.get(code, "�") if re.search(r"(?i)cmex", c.get("fontname", "")) else "�"
            w, h = float(page.width), float(page.height)
            rules = [l for l in list(page.lines) + [r for r in page.rects if r["bottom"] - r["top"] < 1.2]
                     if abs(l["bottom"] - l["top"]) < 1.2 and l["x1"] - l["x0"] > 2]
            tables = []
            try:
                for t in page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"}):
                    rows = t.extract()
                    if rows and len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                        tables.append({"bbox": t.bbox, "rows": [[clean_text((c or "").replace("\n", " ")).strip() for c in r] for r in rows]})
            except Exception:
                pass
            segs = []
            rows = _rows(chars)
            gutter = _char_gutter(rows, w)
            for row in rows:
                segs.extend(_segments(row, pno, gutter))
            total += sum(len(s.text) for s in segs)
            images = [(im["x0"], im["top"], im["x1"], im["bottom"]) for im in page.images
                      if (im["x1"] - im["x0"]) * (im["bottom"] - im["top"]) > w * h * 0.02]
            pages_out.append({"page": pno, "segs": segs, "width": w, "height": h, "rules": rules,
                              "boxes": _framed_boxes(page, w, h), "tables": tables, "images": images,
                              "gutter": gutter})
            if total > max_chars:
                notes.append("Text truncated: file is very large.")
                break
    _drop_furniture(pages_out)
    body_size = _body_size(pages_out)
    blocks: list[Block] = []
    for pg in pages_out:
        blocks.extend(_page_blocks(pg, body_size))
    _mend_split_words(blocks)
    _label(blocks)
    outline = [{"page": b.page, "title": b.text} for b in blocks if b.role == "heading"]
    return {"pages": n_pages, "read_pages": len(pages_out), "unreadable_pages": unreadable, "blocks": blocks, "outline": outline, "notes": notes,
            "sizes": {pg["page"]: (pg["width"], pg["height"]) for pg in pages_out}}


def _body_size(pages: list[dict]) -> float:
    cnt: Counter = Counter()
    for pg in pages:
        for s in pg["segs"]:
            cnt[s.size] += len(s.text)
    return cnt.most_common(1)[0][0] if cnt else 10.0


def _norm_furniture(t: str) -> str:
    return re.sub(r"\d+", "#", t.lower()).strip()


def _drop_furniture(pages: list[dict]) -> None:
    """Running headers, footers and page numbers: near the page edge and repeated, or a bare page number."""
    if not pages:
        return
    seen: Counter = Counter()
    for pg in pages:
        h = pg["height"]
        keys = {_norm_furniture(s.text) for s in pg["segs"] if s.top < h * 0.08 or s.bottom > h * 0.93}
        seen.update(keys)
    many = max(2, int(len(pages) * 0.5 + 0.5))
    for pg in pages:
        h = pg["height"]
        keep = []
        for s in pg["segs"]:
            edge = s.top < h * 0.08 or s.bottom > h * 0.93
            near_edge = s.top < h * 0.12 or s.bottom > h * 0.88
            if (near_edge and PAGE_NUMBER.match(s.text.strip())) or (edge and len(pages) > 1 and seen[_norm_furniture(s.text)] >= many):
                continue
            keep.append(s)
        pg["segs"] = keep


def _page_blocks(pg: dict, body_size: float) -> list[Block]:
    segs: list[Seg] = pg["segs"]
    if not segs:
        return []
    # text inside ruled tables is read as the table, text inside pictures is figure text
    table_blocks = []
    for t in pg["tables"]:
        bx = t["bbox"]
        inside = [s for s in segs if _inside(s, bx)]
        if not inside:
            continue
        segs = [s for s in segs if s not in inside]
        tb = Block(role="table", segs=inside, page=pg["page"], bbox=tuple(bx), rows=t["rows"])
        tb.text = "\n".join(" | ".join(r) for r in t["rows"])
        table_blocks.append(tb)
    figure_segs = [s for s in segs if any(_inside(s, im) for im in pg["images"])]
    segs = [s for s in segs if s not in figure_segs]
    for i, bx in enumerate(pg["boxes"]):
        for s in segs:
            if s.box < 0 and _inside(s, bx):
                s.box = i
    gutter = pg.get("gutter")
    for s in segs:
        if gutter is None:
            s.col = 0
        elif s.x1 <= gutter + 1:
            s.col = 0
        elif s.x0 >= gutter - 1:
            s.col = 1
        else:
            s.col = -1
    # a box that sits inside one column belongs to that column
    ordered = _reading_order(segs, gutter)
    blocks = _group(ordered, pg, body_size)
    # tables and their positions: put them where they sit in the reading order
    for tb in table_blocks:
        tb.label = ""
        pos = len(blocks)
        tcol = 0 if gutter is None or tb.bbox[2] <= gutter + 1 else (1 if tb.bbox[0] >= gutter - 1 else -1)
        for k, b in enumerate(blocks):
            bcol = 0 if gutter is None or b.bbox[2] <= gutter + 1 else (1 if b.bbox[0] >= gutter - 1 else -1)
            if (bcol == tcol and b.bbox[1] > tb.bbox[1]) or (tcol == 0 and bcol == 1) or (bcol == -1 and b.bbox[1] > tb.bbox[3]):
                pos = k
                break
        blocks.insert(pos, tb)
    return blocks


def _reading_order(segs: list[Seg], gutter: float | None) -> list[Seg]:
    """Top to bottom; inside a two-column band, the whole left column before the right one."""
    segs = sorted(segs, key=lambda s: (s.top, s.x0))
    if gutter is None:
        return segs
    out: list[Seg] = []
    band: list[Seg] = []

    def flush():
        out.extend(sorted([s for s in band if s.col == 0], key=lambda s: (s.top, s.x0)))
        out.extend(sorted([s for s in band if s.col == 1], key=lambda s: (s.top, s.x0)))
        band.clear()

    for s in segs:
        if s.col == -1:
            flush()
            out.append(s)
        else:
            band.append(s)
    flush()
    return out


MONO_FONT = re.compile(r"(?i)(courier|mono|cmtt|consol|menlo|inconsolata|sourcecode|lucidaconsole|typewriter)")


def _is_code_seg(s: Seg) -> bool:
    body = [c for c in s.chars if c["text"].strip()]
    return bool(body) and sum(bool(MONO_FONT.search(c.get("fontname", ""))) for c in body) / len(body) > 0.6


def _is_equation_seg(s: Seg) -> bool:
    t = s.text
    if _is_code_seg(s) or re.fullmatch(r"[•·▪◦∙\-–—*]+", t.strip()):
        return False
    if s.math >= 0.3 and len(t) < 260:
        return True
    letters = sum(ch.isalpha() for ch in t)
    words = re.findall(r"[A-Za-z]{4,}", t)
    return bool(re.search(r"[=∑∫≤≥≈]", t)) and len(words) <= 2 and letters < 40 and s.math >= 0.15


def _is_math_fragment(s: Seg) -> bool:
    """Short pieces of a stacked formula: a denominator, operator limits, an exponent row."""
    t = s.text.strip()
    return len(t) <= 14 and not re.search(r"[A-Za-z]{3,}", t) and not t.endswith(".") and not _is_code_seg(s) \
        and not re.fullmatch(r"[•·▪◦∙\-–—*]+", t) \
        and (s.math > 0 or len(t) <= 4)


def _col_width(segs: list[Seg], col: int, width: float) -> float:
    ws = [x.x1 - x.x0 for x in segs if x.col == col]
    return max(ws) if ws else width


def _is_prose(s: Seg, colw: float) -> bool:
    return (s.x1 - s.x0) > colw * 0.7 and len(s.text.split()) >= 6 and s.math < 0.3


def _group(segs: list[Seg], pg: dict, body_size: float) -> list[Block]:
    blocks: list[Block] = []
    cur: Block | None = None
    widths = {c: _col_width(segs, c, pg["width"]) for c in (-1, 0, 1)}
    table_zone = False  # just after a "Table N" caption: short rows are table cells
    for s in segs:
        text = s.text.strip()
        last = cur.segs[-1] if cur is not None else None
        gap = s.top - last.bottom if last is not None else 0.0
        same_place = last is not None and last.col == s.col and last.box == s.box
        line_gap_ok = last is not None and -2 < gap < max(s.size, last.size) * 0.75
        if table_zone and not (same_place and gap < s.size * 2.2 and not _is_prose(s, widths.get(s.col, pg["width"]))
                               and not CAPTION.match(text) and not _looks_heading(s, body_size)):
            table_zone = False
        if table_zone:
            if cur.role != "table":
                cur = Block(role="table", page=pg["page"], box=s.box)
                blocks.append(cur)
            cur.segs.append(s)
            continue
        is_eq = _is_equation_seg(s) or (EQ_TAG.match(text) is not None and cur is not None and cur.role == "equation")
        role = "equation" if is_eq else "paragraph"
        if role == "paragraph" and _is_math_fragment(s):
            role = "equation"
        # maths inside a sentence that runs on from the line above stays in the paragraph
        if role == "equation" and cur is not None and cur.role == "paragraph" and same_place and -2 < gap < s.size * 0.4 \
                and abs(s.x0 - min(x.x0 for x in cur.segs)) < 2.5 and not _ends_sentence(last.text):
            role = "paragraph"
        if role == "paragraph":
            if CAPTION.match(text) and (cur is None or cur.role != "caption" or not same_place or gap > s.size):
                role = "caption"
            elif _looks_heading(s, body_size):
                role = "heading"
        new = cur is None
        if cur is not None:
            if role == "equation" and cur.role == "equation":
                new = not (same_place and -s.size * 1.5 < gap < s.size * 1.3)
            elif role in ("caption", "heading", "equation") or cur.role in ("heading", "equation", "table"):
                new = True
                if role == "heading" and cur.role == "heading" and same_place and line_gap_ok and abs(s.size - last.size) < 0.6:
                    new = False  # a heading that wraps onto a second line
            elif cur.role == "caption":
                # a bold "Box 1: Population model" title line ends where the plain text starts
                new = not (same_place and line_gap_ok) or (cur.segs[0].bold and not s.bold and len(cur.segs) == 1)
            else:
                indent = s.x0 - min(x.x0 for x in cur.segs) > s.size * 0.8 and s.col == last.col
                new = not (same_place and line_gap_ok and abs(s.size - last.size) < 1.0) or (indent and last.x1 < pg["width"] * 0.98 and _ends_sentence(last.text))
        if new:
            cur = Block(role=role, page=pg["page"], box=s.box)
            blocks.append(cur)
        cur.segs.append(s)
        m = CAPTION.match(text)
        if role == "caption" and m and m.group(1).lower() == "table":
            table_zone = True
    blocks = _merge_fragments(blocks)
    for b in blocks:
        b.bbox = (min(s.x0 for s in b.segs), min(s.top for s in b.segs), max(s.x1 for s in b.segs), max(s.bottom for s in b.segs))
        if b.role == "equation":
            b.text, b.number = _equation_block_text(b, pg)
        elif b.role == "table":
            b.rows = _text_table(b.segs)
            b.text = "\n".join(" | ".join(r) for r in b.rows)
        else:
            b.text = join_lines([s.text for s in b.segs])
    # a big, bold, short first block on page 1 is the title
    if pg["page"] == 1 and blocks:
        first = [b for b in blocks[:4] if b.role in ("heading", "paragraph")]
        if first:
            big = max(first, key=lambda b: max(s.size for s in b.segs))
            if max(s.size for s in big.segs) > body_size * 1.4 and len(big.text) < 250:
                big.role = "title"
    return [b for b in blocks if b.text.strip()]


def _text_table(segs: list[Seg]) -> list[list[str]]:
    """Rows and cells of a table drawn without vertical rules: rows by height, cells at wide gaps."""
    rows: list[list[Seg]] = []
    for s in sorted(segs, key=lambda s: (s.top, s.x0)):
        if rows and abs(rows[-1][0].mid - s.mid) < s.size * 0.45:
            rows[-1].append(s)
        else:
            rows.append([s])
    out = []
    for r in rows:
        chars = sorted((c for s in r for c in s.chars if c["text"].strip()), key=lambda c: c["x0"])
        if not chars:
            continue
        size = _dominant_size(chars)
        cells, cur = [], [chars[0]]
        for c in chars[1:]:
            if c["x0"] - cur[-1]["x1"] > size * 0.8:
                cells.append(cur)
                cur = [c]
            else:
                cur.append(c)
        cells.append(cur)
        out.append([_linear_text(cs, size) for cs in cells])
    return out


def _merge_fragments(blocks: list[Block]) -> list[Block]:
    """Equation pieces that were read as their own block join the equation next to them."""
    def frag(b):
        return b.role == "equation" and all(_is_math_fragment(s) for s in b.segs)

    def near(a, b):
        sa, sb = a.segs[-1], b.segs[0]
        return sa.col == sb.col and sa.box == sb.box and -sa.size * 1.5 < sb.top - sa.bottom < sa.size * 1.6

    out: list[Block] = []
    for b in blocks:
        if out and out[-1].role == "equation" and b.role == "equation" and (frag(b) or frag(out[-1])) and near(out[-1], b):
            out[-1].segs.extend(b.segs)
            continue
        out.append(b)
    for b in out:
        if frag(b) and not any(_is_equation_seg(s) for s in b.segs):
            b.role = "paragraph"
    return out


def _mend_split_words(blocks: list[Block]) -> None:
    """A word hyphenated at the bottom of a column or page is put back together in the first block."""
    paras = [b for b in blocks if b.role == "paragraph"]
    for a, b in zip(paras, paras[1:]):
        m = re.search(r"([a-zà-ÿ])-$", a.text)
        n = re.match(r"([a-zà-ÿ][^\s]*)\s*", b.text)
        if m and n:
            a.text = a.text[:-1] + n.group(1)
            b.text = b.text[n.end():]


def _ends_sentence(t: str) -> bool:
    return t.rstrip().endswith((".", ":", "?", "!"))


def _looks_heading(s: Seg, body_size: float) -> bool:
    t = s.text.strip()
    if len(t) > 90 or len(t) < 2 or t.endswith((",", ";")) or not re.search(r"[A-Za-z]", t):
        return False
    bigger = s.size > body_size * 1.12
    numbered = NUMBERED_HEADING.match(t) is not None and len(t.split()) <= 10 and not t.rstrip().endswith(".")
    return (bigger and len(t.split()) <= 16) or (s.bold and len(t.split()) <= 12 and not _ends_sentence(t) or
                                                (s.bold and len(t.split()) <= 6)) or (numbered and (s.bold or bigger))


def _equation_block_text(b: Block, pg: dict) -> tuple[str, str]:
    chars = [c for s in b.segs for c in s.chars]
    tag = ""
    # an equation number at the right edge: "(1)"
    for s in b.segs:
        if EQ_TAG.match(s.text.strip()):
            tag = EQ_TAG.match(s.text.strip()).group(1)
            ids = {id(c) for c in s.chars}
            chars = [c for c in chars if id(c) not in ids]
    x0, top, x1, bottom = b.bbox
    rules = [r for r in pg["rules"] if r["x0"] >= x0 - 2 and r["x1"] <= x1 + 2 and top - 2 <= r["top"] <= bottom + 2]
    if not tag:
        m = re.search(r"\((\d+[a-z]?)\)\s*$", "".join(c["text"] for c in sorted(chars, key=lambda c: c["x0"])))
        if m:
            tag = m.group(1)
            # drop the trailing tag glyphs
            tail = sorted(chars, key=lambda c: c["x0"])[-len(m.group(0).replace(" ", "")):]
            ids = {id(c) for c in tail}
            chars = [c for c in chars if id(c) not in ids]
    return equation_text(chars, rules), tag


def join_lines(lines: list[str]) -> str:
    """Join the lines of a paragraph: words split by a hyphen at a line end are put back together."""
    out = ""
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        if not out:
            out = ln
        elif re.search(r"[a-zà-ÿ]-$", out) and re.match(r"[a-zà-ÿ]", ln):
            out = out[:-1] + ln
        else:
            out += " " + ln
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


# ── labels people can read ─────────────────────────────────────────────────
def _short(t: str, n: int = 48) -> str:
    t = re.sub(r"^(\d+(\.\d+)*\.?|[IVX]+\.)\s+", "", t.strip())
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def _label(blocks: list[Block]) -> None:
    section = ""
    eq_count = 0
    table_count = 0
    box_names: dict[tuple, str] = {}
    box_count = 0
    for b in blocks:
        where = f"Page {b.page}"
        if b.role == "heading":
            section = _short(b.text)
        if b.box >= 0:
            key = (b.page, b.box)
            if key not in box_names:
                m = CAPTION.match(b.text)
                if m and m.group(1).lower() == "box":
                    box_names[key] = f"Box {m.group(2)}"
                else:
                    box_count += 1
                    box_names[key] = f"Box {box_count}" if not b.role == "heading" else f"Box: {_short(b.text, 32)}"
        inbox = box_names.get((b.page, b.box), "") if b.box >= 0 else ""
        if b.role == "title":
            b.label = f"{where} · Title"
        elif b.role == "heading":
            b.label = f"{where} · {inbox + ' · ' if inbox else ''}{_short(b.text)}"
        elif b.role == "caption":
            m = CAPTION.match(b.text)
            kind = m.group(1).capitalize() if m else "Figure"
            kind = "Figure" if kind.lower().startswith("fig") else kind
            b.number = m.group(2) if m else ""
            b.label = f"{where} · {kind} {b.number} caption".replace("  ", " ")
        elif b.role == "equation":
            eq_count += 1
            name = f"Equation {b.number}" if b.number else f"Equation {eq_count}"
            b.label = f"{where} · {inbox + ' · ' if inbox else ''}{name}"
        elif b.role == "table":
            table_count += 1
            b.label = f"{where} · Table {table_count}"
        else:
            b.label = f"{where} · {inbox or section or 'Text'}"
    # tables named by their caption, when one sits right next to them
    for i, b in enumerate(blocks):
        if b.role != "table":
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(blocks) and blocks[j].role == "caption" and blocks[j].label.endswith("caption") \
                    and blocks[j].page == b.page and " Table " in blocks[j].label:
                b.number = blocks[j].number
                b.label = f"Page {b.page} · Table {b.number}"
                break
