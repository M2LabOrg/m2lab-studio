"""Scanning: turn a phone photo of a page into a clean, flat, readable scan, and read its text.

Two jobs, both local (nothing here calls a model or the network):

* ``clean_page``   finds the sheet of paper in a photo, flattens it (perspective
                   correction), straightens small tilts, evens out shadows and
                   boosts contrast, like a document scanner app. It also drops
                   the photo's metadata (EXIF, including GPS location).
* ``ocr_image``    reads the text with RapidOCR (Apache-2.0, PP-OCR models,
                   runs on the CPU with ONNX Runtime) and returns each line with
                   its box on the page, so the review studio can show where a
                   value was read.

Both need the optional ``scan`` extra (``pip install 'm2lab-studio[scan]'``:
rapidocr, onnxruntime, opencv-python-headless, numpy; all Apache, MIT or BSD).
Without it, cleaning falls back to rotation and contrast only, and text in
photos is read by the agent's vision model when one is connected.
"""

from __future__ import annotations

import io
import logging
import os
import threading
from dataclasses import dataclass, field

from PIL import Image, ImageOps

log = logging.getLogger("m2lab.scan")

MAX_SIDE = 2400            # longest side kept after cleaning (plenty for OCR, small files)
MAX_PIXELS = 60_000_000    # decompression-bomb guard for uploads
KINDS = {
    "receipt": "Receipt",
    "book": "Book pages",
    "note": "Notes",
    "document": "Document",
}


@dataclass
class CleanInfo:
    cropped: bool = False          # the page edges were found and the page was flattened
    deskew_degrees: float = 0.0
    enhanced: bool = False
    width: int = 0
    height: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"cropped": self.cropped, "deskew_degrees": round(self.deskew_degrees, 2), "enhanced": self.enhanced,
                "width": self.width, "height": self.height, "notes": self.notes}


def _cv():
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return None, None
    import cv2
    import numpy as np

    return cv2, np


def open_image(data: bytes) -> Image.Image:
    """Open untrusted image bytes safely and apply the camera's rotation."""
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width * im.height > MAX_PIXELS:
        raise ValueError("The photo is too large.")
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


def _order(pts):
    """Corners as top-left, top-right, bottom-right, bottom-left."""
    import numpy as np

    pts = np.asarray(pts, dtype="float32").reshape(4, 2)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], dtype="float32")


def find_page(im: Image.Image):
    """The four corners of the sheet of paper in the photo (in ``im`` pixels), or None."""
    cv2, np = _cv()
    if cv2 is None:
        return None
    arr = np.asarray(im)
    scale = 800 / max(arr.shape[:2])
    small = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else arr.copy()
    scale = min(scale, 1.0)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    area = gray.shape[0] * gray.shape[1]
    candidates = []
    # 1) edges; 2) bright paper on a darker table (Otsu). Whichever finds a clean 4-sided shape wins.
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=2)
    _, bright = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    for mask in (edges, bright):
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
            a = cv2.contourArea(c)
            if a < 0.15 * area or a > 0.98 * area:
                continue
            peri = cv2.arcLength(c, True)
            for eps in (0.02, 0.03, 0.05):
                approx = cv2.approxPolyDP(c, eps * peri, True)
                if len(approx) == 4 and cv2.isContourConvex(approx):
                    candidates.append((a, approx))
                    break
    if not candidates:
        return None
    _, best = max(candidates, key=lambda x: x[0])
    return _order(best.reshape(4, 2) / scale)


def _warp(im: Image.Image, quad) -> Image.Image:
    cv2, np = _cv()
    tl, tr, br, bl = quad
    w = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    h = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    if w < 50 or h < 50:
        return im
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype="float32")
    m = cv2.getPerspectiveTransform(quad.astype("float32"), dst)
    out = cv2.warpPerspective(np.asarray(im), m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    t = max(2, int(min(w, h) * 0.008))  # trim a hair so no table shows at the edges
    return Image.fromarray(out[t:h - t, t:w - t])


def _skew_angle(im: Image.Image) -> float:
    """Small tilt of the text lines in degrees (positive = counter-clockwise), 0 if unsure."""
    cv2, np = _cv()
    if cv2 is None:
        return 0.0
    gray = np.asarray(im.convert("L"))
    scale = 1000 / max(gray.shape)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    lines = cv2.HoughLinesP(cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 15), np.uint8)), 1, np.pi / 720,
                            threshold=80, minLineLength=gray.shape[1] // 6, maxLineGap=10)
    if lines is None:
        return 0.0
    angles = []
    for x1, y1, x2, y2 in lines[:, 0]:
        ang = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if abs(ang) < 15:
            angles.append(ang)
    if len(angles) < 3:
        return 0.0
    a = float(np.median(angles))
    return -a if abs(a) >= 0.3 else 0.0


def _enhance(im: Image.Image) -> Image.Image:
    """Even out shadows and lift the paper to white, keeping colour (stamps, highlighter, photos in books)."""
    cv2, np = _cv()
    if cv2 is None:
        return ImageOps.autocontrast(im, cutoff=1)
    arr = np.asarray(im).astype("float32")
    k = max(31, (max(arr.shape[:2]) // 25) | 1)
    bg = cv2.medianBlur(cv2.resize(np.asarray(im), None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA), 21)
    bg = cv2.GaussianBlur(cv2.resize(bg, (arr.shape[1], arr.shape[0]), interpolation=cv2.INTER_LINEAR), (k, k), 0)
    flat = np.clip(arr / np.maximum(bg.astype("float32"), 1) * 245, 0, 255).astype("uint8")
    return ImageOps.autocontrast(Image.fromarray(flat), cutoff=0.5)


def clean_page(data: bytes, crop: bool = True, enhance: bool = True) -> tuple[Image.Image, CleanInfo]:
    """Clean one photo of a page. Returns the cleaned image (RGB, no metadata) and what was done."""
    im = open_image(data)
    info = CleanInfo()
    if max(im.size) > MAX_SIDE * 1.5:  # work at a sensible size
        im.thumbnail((int(MAX_SIDE * 1.5), int(MAX_SIDE * 1.5)), Image.LANCZOS)
    if crop:
        try:
            quad = find_page(im)
        except Exception as exc:  # cleaning is best effort
            quad = None
            info.notes.append(f"Edge detection failed: {type(exc).__name__}")
        if quad is not None:
            im = _warp(im, quad)
            info.cropped = True
        elif _cv()[0] is None:
            info.notes.append("Install the scan extra to crop and flatten pages automatically.")
        else:
            info.notes.append("The page edges were not found, so the photo was kept as taken.")
        try:
            angle = _skew_angle(im)
        except Exception:
            angle = 0.0
        if angle:
            im = im.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=(255, 255, 255))
            info.deskew_degrees = angle
    if enhance:
        im = _enhance(im)
        info.enhanced = True
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    info.width, info.height = im.size
    return im, info


def safe_reencode(data: bytes) -> Image.Image:
    """Open, rotate upright and re-encode a photo without cleaning it (drops EXIF and GPS)."""
    im = open_image(data)
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    return im


def to_jpeg(im: Image.Image, quality: int = 88) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True)  # no exif= argument: metadata is not written
    return buf.getvalue()


def to_pdf(pages: list[Image.Image]) -> bytes:
    buf = io.BytesIO()
    first, rest = pages[0], pages[1:]
    first.save(buf, "PDF", save_all=True, append_images=rest, resolution=200.0)
    return buf.getvalue()


# ── OCR ─────────────────────────────────────────────────────────────────────
_ENGINE = None
_ENGINE_LOCK = threading.Lock()
_ENGINE_FAILED = False


def ocr_available() -> bool:
    if os.environ.get("M2LAB_OCR", "").lower() in {"0", "off", "false", "no"}:
        return False
    try:
        import rapidocr  # noqa: F401
    except ImportError:
        return False
    return not _ENGINE_FAILED


def _engine():
    global _ENGINE, _ENGINE_FAILED
    with _ENGINE_LOCK:
        if _ENGINE is None and not _ENGINE_FAILED:
            try:
                from rapidocr import RapidOCR

                logging.getLogger("RapidOCR").setLevel(logging.WARNING)
                _ENGINE = RapidOCR()
            except Exception as exc:  # missing models, broken onnxruntime, ...
                log.warning("OCR is not available: %s", exc)
                _ENGINE_FAILED = True
        return _ENGINE


def ocr_image(path_or_image, min_score: float = 0.5) -> list[dict]:
    """Text lines in reading order: ``[{"text", "score", "box": {x, y, w, h} as page fractions}]``.

    Returns ``[]`` when OCR is not installed or finds nothing.
    """
    if not ocr_available():
        return []
    eng = _engine()
    if eng is None:
        return []
    im = path_or_image if isinstance(path_or_image, Image.Image) else Image.open(path_or_image)
    im = im.convert("RGB")
    W, H = im.size
    import numpy as np

    with _ENGINE_LOCK:  # the ONNX session is not guaranteed thread-safe
        res = eng(np.asarray(im))
    if not getattr(res, "txts", None):
        return []
    items = []
    for text, score, box in zip(res.txts, res.scores, res.boxes):
        if score < min_score or not str(text).strip():
            continue
        xs, ys = [float(p[0]) for p in box], [float(p[1]) for p in box]
        x0, x1, y0, y1 = max(min(xs), 0), min(max(xs), W), max(min(ys), 0), min(max(ys), H)
        items.append({"text": str(text).strip(), "score": round(float(score), 3),
                      "box": {"x": round(x0 / W, 4), "y": round(y0 / H, 4), "w": round((x1 - x0) / W, 4),
                              "h": round((y1 - y0) / H, 4)}})
    return reading_order(items)


def reading_order(items: list[dict]) -> list[dict]:
    """Merge boxes that sit on the same line (left to right), lines top to bottom.

    Receipts print "TOTAL" on the left and the amount on the right: OCR returns them as two boxes, and the
    parsers need them on one line.
    """
    items = sorted(items, key=lambda it: it["box"]["y"] + it["box"]["h"] / 2)
    rows: list[list[dict]] = []
    for it in items:
        cy, hh = it["box"]["y"] + it["box"]["h"] / 2, it["box"]["h"]
        if rows:
            last = rows[-1]
            ly = sum(x["box"]["y"] + x["box"]["h"] / 2 for x in last) / len(last)
            lh = sum(x["box"]["h"] for x in last) / len(last)
            if abs(cy - ly) < 0.5 * min(hh, lh):
                last.append(it)
                continue
        rows.append([it])
    out = []
    for row in rows:
        row.sort(key=lambda it: it["box"]["x"])
        x0 = min(it["box"]["x"] for it in row)
        y0 = min(it["box"]["y"] for it in row)
        x1 = max(it["box"]["x"] + it["box"]["w"] for it in row)
        y1 = max(it["box"]["y"] + it["box"]["h"] for it in row)
        out.append({"text": "  ".join(it["text"] for it in row), "score": min(it["score"] for it in row),
                    "box": {"x": x0, "y": y0, "w": round(x1 - x0, 4), "h": round(y1 - y0, 4)},
                    "parts": [{"text": it["text"], "box": it["box"]} for it in row]})
    return out
