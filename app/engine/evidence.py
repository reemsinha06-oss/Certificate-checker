"""Evidence images: the genuine reference on the left, the submission (lined up
with it) on the right, with every finding boxed. Optional privacy mode blurs
the names so results can be shown on a projector."""
from __future__ import annotations

import cv2
import numpy as np

PANEL_W = 900
RED = (40, 40, 220)
ORANGE = (0, 140, 255)
AMBER = (0, 190, 255)
GREEN = (60, 160, 60)


def _fit(img, w=PANEL_W):
    h = round(img.shape[0] * w / img.shape[1])
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)


def _blur_regions(img, regions):
    h, w = img.shape[:2]
    out = img.copy()
    for b in regions:
        x0, y0 = int(max(0, b[0]) * w), int(max(0, b[1]) * h)
        x1, y1 = int(min(1, b[2]) * w), int(min(1, b[3]) * h)
        if x1 - x0 > 4 and y1 - y0 > 4:
            out[y0:y1, x0:x1] = cv2.GaussianBlur(out[y0:y1, x0:x1], (0, 0), 12)
    return out


def _boxes(img, boxes, colour, thick=3, pad=0.004):
    h, w = img.shape[:2]
    for b in boxes:
        cv2.rectangle(img, (int((b[0] - pad) * w), int((b[1] - pad) * h)),
                      (int((b[2] + pad) * w), int((b[3] + pad) * h)), colour, thick)


def _banner(text, w, colour=(40, 40, 40)):
    bar = np.full((44, w, 3), 255, np.uint8)
    cv2.putText(bar, text, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.75, colour, 2, cv2.LINE_AA)
    return bar


def side_by_side(ref, aligned, regions, changed, style, verdict_label, colour,
                 redact=False) -> np.ndarray:
    left = ref.copy()
    right = aligned.copy()
    if redact:
        left, right = _blur_regions(left, regions), _blur_regions(right, regions)
    ov = left.copy()
    h, w = ov.shape[:2]
    for b in regions:
        cv2.rectangle(ov, (int(b[0] * w), int(b[1] * h)), (int(b[2] * w), int(b[3] * h)), AMBER, -1)
    left = cv2.addWeighted(ov, 0.18, left, 0.82, 0)
    left, right = _fit(left), _fit(right)
    _boxes(left, regions, AMBER, 2)
    _boxes(right, changed, RED, 3)
    _boxes(right, style, ORANGE, 3)
    gap = np.full((left.shape[0], 16, 3), 255, np.uint8)
    body = np.hstack([left, gap, right])
    head = np.hstack([_banner("Genuine design (amber = name fields)", PANEL_W), gap[:44],
                      _banner(verdict_label, PANEL_W, colour)])
    legend = _banner("Red: design differs   Orange: name lettering differs", body.shape[1], (90, 90, 90))
    return np.vstack([head, body, legend])


def single(img, label, colour=(90, 90, 90), redact=False) -> np.ndarray:
    pic = _fit(cv2.GaussianBlur(img, (0, 0), 6) if redact else img)
    return np.vstack([_banner(label, pic.shape[1], colour), pic])
