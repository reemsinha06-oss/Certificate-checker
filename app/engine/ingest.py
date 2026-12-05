"""Turn an uploaded file (PDF, JPG, PNG, WEBP...) into a ``Document``: a normalised
page image, its PDF text layer (if any), OCR words and raw metadata."""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageOps

from . import metadata as md
from .ocr import detect_rotation, ocr_words
from .util import sha256_bytes

NORM_LONG = 1600   # long side (px) of the image used for visual comparison
OCR_LONG = 2400    # long side (px) of the image used for OCR

pymupdf.TOOLS.mupdf_display_errors(False)


class UnsupportedFile(ValueError):
    pass


@dataclass
class Document:
    filename: str
    sha256: str
    kind: str                         # "pdf" or "image"
    image: np.ndarray                 # BGR, long side NORM_LONG
    hires: np.ndarray                 # BGR, long side OCR_LONG
    spans: list = field(default_factory=list)   # PDF text spans, normalised boxes
    meta: dict = field(default_factory=dict)
    crop: list | None = None          # normalised crop applied to the raw page
    source_px: int = 10000            # long side of the original pixels (low = blurry upload)
    rotation: int = 0
    _ocr: list | None = None

    @property
    def aspect(self) -> float:
        h, w = self.image.shape[:2]
        return w / h

    @property
    def words(self) -> list[dict]:
        """OCR words (computed once, lazily)."""
        if self._ocr is None:
            self._ocr = ocr_words(self.hires)
        return self._ocr

    @property
    def pdf_text(self) -> str:
        return " ".join(s["text"] for s in self.spans)

    @property
    def text(self) -> str:
        from .ocr import ocr_text
        return (self.pdf_text + " " + ocr_text(self.words, 40)).strip()


def _resize_long(img: np.ndarray, long_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    f = long_side / max(h, w)
    interp = cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC
    return cv2.resize(img, (max(1, round(w * f)), max(1, round(h * f))), interpolation=interp)


def autocrop_borders(img: np.ndarray) -> tuple[np.ndarray, list | None]:
    """Trim flat black (or flat pure-white) bars around a certificate, e.g. phone
    screenshots or a photo pasted onto an A4 page."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    h, w = g.shape

    def flat(line):
        return line.std() < 6 and (line.mean() < 40 or (line.mean() > 250 and line.std() < 1.5))

    top, bottom, left, right = 0, h, 0, w
    while top < bottom - 10 and flat(g[top, left:right]):
        top += 1
    while bottom - 1 > top + 10 and flat(g[bottom - 1, left:right]):
        bottom -= 1
    while left < right - 10 and flat(g[top:bottom, left]):
        left += 1
    while right - 1 > left + 10 and flat(g[top:bottom, right - 1]):
        right -= 1
    if (bottom - top) * (right - left) < 0.2 * h * w:
        return img, None
    if top < 0.01 * h and bottom > 0.99 * h and left < 0.01 * w and right > 0.99 * w:
        return img, None
    return img[top:bottom, left:right].copy(), [left / w, top / h, right / w, bottom / h]


def load(raw: bytes, filename: str) -> Document:
    head = raw[:1024]
    if b"%PDF-" in head:
        return _load_pdf(raw, filename)
    try:
        return _load_image(raw, filename)
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFile(f"{filename}: not a PDF or a readable image ({exc})") from exc


def _render(page, long_side: int) -> np.ndarray:
    z = long_side / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _load_pdf(raw: bytes, filename: str) -> Document:
    try:
        doc = pymupdf.open(stream=raw, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFile(f"{filename}: damaged PDF ({exc})") from exc
    if doc.page_count == 0:
        raise UnsupportedFile(f"{filename}: PDF has no pages")
    page = doc[0]
    meta = md.extract_pdf(doc, raw)
    w, h = page.rect.width, page.rect.height
    spans = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            for s in line.get("spans", []):
                text = s["text"].strip()
                if not text:
                    continue
                x0, y0, x1, y1 = s["bbox"]
                font = s["font"]
                spans.append({
                    "text": text,
                    "font": font.split("+", 1)[-1],
                    "size": round(s["size"], 1),
                    "color": s["color"],
                    "flags": s["flags"],
                    "box": [x0 / w, y0 / h, x1 / w, y1 / h],
                })
    norm = _render(page, NORM_LONG)
    hires = _render(page, OCR_LONG)
    crop = None
    source_px = 10000
    if not spans:  # image-only PDF: may be a photo/screenshot pasted on a page
        sizes = [max(im[2], im[3]) for im in page.get_images(full=True)]
        source_px = max(sizes) if sizes else 10000
        norm2, crop = autocrop_borders(norm)
        if crop:
            norm = _resize_long(norm2, NORM_LONG)
            hh, ww = hires.shape[:2]
            hires = _resize_long(hires[int(crop[1] * hh):int(crop[3] * hh),
                                       int(crop[0] * ww):int(crop[2] * ww)], OCR_LONG)
            source_px = int(source_px * max(crop[2] - crop[0], crop[3] - crop[1]))
    return Document(filename=filename, sha256=sha256_bytes(raw), kind="pdf", image=norm,
                    hires=hires, spans=spans, meta=meta, crop=crop, source_px=source_px)


def _load_image(raw: bytes, filename: str) -> Document:
    im = Image.open(io.BytesIO(raw))
    im.load()
    meta = md.extract_image(im, raw)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    im = im.convert("RGB")
    arr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
    arr, crop = autocrop_borders(arr)
    rotation = 0
    h, w = arr.shape[:2]
    if h > w * 1.1:  # portrait photo of a (usually landscape) certificate
        rotation = detect_rotation(_resize_long(arr, 1400))
        if rotation:
            code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                    270: cv2.ROTATE_90_COUNTERCLOCKWISE}[rotation]
            arr = cv2.rotate(arr, code)
    return Document(filename=filename, sha256=sha256_bytes(raw), kind="image",
                    image=_resize_long(arr, NORM_LONG), hires=_resize_long(arr, OCR_LONG),
                    spans=[], meta=meta, crop=crop, rotation=rotation, source_px=max(arr.shape[:2]))
