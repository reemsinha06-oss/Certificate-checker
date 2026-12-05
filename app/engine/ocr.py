"""Thin wrapper around Tesseract OCR.

We run two page-segmentation modes and merge the words: mode 3 ("automatic")
keeps lines together and often reads script fonts, mode 11 ("sparse text")
finds small scattered text such as signatory titles."""
from __future__ import annotations

import cv2
import numpy as np
import pytesseract

from .util import norm_text


def _words(gray: np.ndarray, psm: int) -> list[dict]:
    h, w = gray.shape[:2]
    data = pytesseract.image_to_data(gray, config=f"--oem 1 --psm {psm}",
                                     output_type=pytesseract.Output.DICT)
    out = []
    for i, text in enumerate(data["text"]):
        text = norm_text(text).strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not text or conf < 0:
            continue
        x, y, bw, bh = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        out.append({
            "text": text, "conf": conf,
            "box": [x / w, y / h, (x + bw) / w, (y + bh) / h],
            "line": (psm, data["block_num"][i], data["par_num"][i], data["line_num"][i]),
        })
    return out


def _overlap(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(area, 1e-9)


def ocr_words(img_bgr: np.ndarray) -> list[dict]:
    """All words on the page with confidence and normalised [x0,y0,x1,y1] boxes."""
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    words = _words(gray, 3)
    for w in _words(gray, 11):
        if not any(_overlap(w["box"], v["box"]) > 0.5 for v in words):
            words.append(w)
    return words


def ocr_text(words: list[dict], min_conf: float = 0) -> str:
    return " ".join(w["text"] for w in words if w["conf"] >= min_conf)


def ocr_region(img_bgr: np.ndarray, box, pad: float = 0.008) -> tuple[str, float, str]:
    """OCR one rectangular region (normalised box).

    Returns (text of the tallest line, its mean confidence, all text in the region).
    The tallest line is almost always the recipient's name; smaller lines that
    sneak into the region ("This certificate is presented to") are ignored."""
    h, w = img_bgr.shape[:2]
    x0 = int(max(0, (box[0] - pad) * w)); x1 = int(min(w, (box[2] + pad) * w))
    y0 = int(max(0, (box[1] - pad) * h)); y1 = int(min(h, (box[3] + pad) * h))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return "", 0.0, ""
    crop = cv2.cvtColor(img_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    if crop.shape[0] < 60:  # small text: upscale so Tesseract can read it
        f = 60 / crop.shape[0]
        crop = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    best = ("", 0.0, "")
    for psm in (6, 7):
        good = [x for x in _words(crop, psm) if x["conf"] > 30]
        if not good:
            continue
        lines: dict = {}
        for x in good:
            lines.setdefault(x["line"], []).append(x)
        scored = []
        for ws in lines.values():
            txt = " ".join(x["text"] for x in ws)
            if sum(c.isalnum() for c in txt) < 2:
                continue
            height = float(np.median([x["box"][3] - x["box"][1] for x in ws]))
            scored.append((height, txt, float(np.mean([x["conf"] for x in ws]))))
        if not scored:
            continue
        height, txt, conf = max(scored)
        full = " ".join(x["text"] for x in good)
        if conf > best[1]:
            best = (txt, conf, full)
        if conf >= 80:
            break
    return best


def detect_rotation(img_bgr: np.ndarray) -> int:
    """Angle (0/90/180/270) Tesseract thinks the page is rotated by; 0 if unsure."""
    try:
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        osd = pytesseract.image_to_osd(gray, config="--psm 0",
                                       output_type=pytesseract.Output.DICT)
        if float(osd.get("orientation_conf", 0)) >= 2.0:
            return int(osd.get("rotate", 0)) % 360
    except Exception:
        pass
    return 0
