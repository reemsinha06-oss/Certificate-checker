"""Image-comparison primitives used both when learning an event's fingerprint and
when checking a submission against it."""
from __future__ import annotations

import cv2
import numpy as np

COMPARE_W = 800        # width (px) at which pixel differences are computed


def _lab(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)


def diff_map(ref: np.ndarray, sub: np.ndarray, coverage: np.ndarray | None = None) -> np.ndarray:
    """Per-pixel visual difference (compare scale) between two aligned images.

    Brightness/contrast of the submission is matched to the reference first, and
    differences right on sharp edges are discounted, so harmless re-compression,
    screenshots and sub-pixel shifts stay near zero while changed text lights up."""
    H, W = ref.shape[:2]
    h = round(H * COMPARE_W / W)
    r = cv2.resize(ref, (COMPARE_W, h), interpolation=cv2.INTER_AREA)
    s = cv2.resize(sub, (COMPARE_W, h), interpolation=cv2.INTER_AREA)
    rl, sl = _lab(r), _lab(s)
    rl = cv2.GaussianBlur(rl, (0, 0), 1.0)
    sl = cv2.GaussianBlur(sl, (0, 0), 1.0)
    m = np.ones((h, COMPARE_W), bool)
    if coverage is not None:
        m = cv2.resize(coverage, (COMPARE_W, h), interpolation=cv2.INTER_NEAREST) > 0
    for c in range(3):  # match mean/std per channel over the covered area
        a, b = rl[..., c][m], sl[..., c][m]
        if a.size > 100 and b.std() > 1e-3:
            sl[..., c] = (sl[..., c] - b.mean()) * (a.std() / b.std()) + a.mean()
    dL = np.abs(rl[..., 0] - sl[..., 0])
    dab = np.sqrt((rl[..., 1] - sl[..., 1]) ** 2 + (rl[..., 2] - sl[..., 2]) ** 2)
    D = np.maximum(dL, 1.5 * dab)
    gx = cv2.Sobel(rl[..., 0], cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(rl[..., 0], cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.dilate(np.sqrt(gx * gx + gy * gy), np.ones((3, 3), np.uint8))
    D = D - 0.12 * grad
    D[~m] = 0
    return np.clip(D, 0, 255)


def changed_mask(D: np.ndarray, thr: float, min_area: int = 40) -> np.ndarray:
    m = (D > thr).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    out = np.zeros_like(m)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            out[lab == i] = 1
    return out


def boxes_of(mask: np.ndarray, merge_px: int = 10, max_boxes: int = 25) -> list[list[float]]:
    """Normalised bounding boxes of the blobs in a (compare-scale) mask."""
    h, w = mask.shape
    m = cv2.dilate(mask.astype(np.uint8), np.ones((merge_px, merge_px), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    boxes = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        boxes.append((area, [x / w, y / h, (x + bw) / w, (y + bh) / h]))
    boxes.sort(key=lambda t: -t[0])
    return [b for _, b in boxes[:max_boxes]]


def box_mask(shape, boxes, value=255) -> np.ndarray:
    h, w = shape[:2]
    m = np.zeros((h, w), np.uint8)
    for b in boxes:
        x0, y0, x1, y1 = (int(max(0, b[0]) * w), int(max(0, b[1]) * h),
                          int(min(1, b[2]) * w), int(min(1, b[3]) * h))
        m[y0:y1, x0:x1] = value
    return m


def expand_box(b, big_text: bool) -> list[float]:
    """Grow the box of a name/USN so longer or shorter names still fall inside."""
    x0, y0, x1, y1 = b
    bw, bh = x1 - x0, y1 - y0
    cx = (x0 + x1) / 2
    half = max(bw / 2 * 1.5, 0.2) if big_text else max(bw / 2 * 1.25, bw / 2 + 0.04)
    return [max(0.02, cx - half), max(0.0, y0 - 0.12 * bh), min(0.98, cx + half), min(1.0, y1 + 0.12 * bh)]


def regions_from_mask(mask: np.ndarray, max_regions: int = 8) -> list[list[float]]:
    """Group a variable-field mask into a few rectangular regions (normalised)."""
    h, w = mask.shape
    m = cv2.dilate((mask > 0).astype(np.uint8), np.ones((3, max(3, w // 40)), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    regs = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 0.0004 * h * w:
            continue
        regs.append((area, [x / w, y / h, (x + bw) / w, (y + bh) / h]))
    regs.sort(key=lambda t: -t[0])
    regs = [r for _, r in regs[:max_regions]]
    regs.sort(key=lambda r: (r[1], r[0]))
    return regs


def _crop(img, box):
    h, w = img.shape[:2]
    x0, y0 = int(max(0, box[0]) * w), int(max(0, box[1]) * h)
    x1, y1 = int(min(1, box[2]) * w), int(min(1, box[3]) * h)
    return img[y0:y1, x0:x1], (x0, y0)


def to_cielab(lab8) -> np.ndarray:
    lab8 = np.asarray(lab8, np.float32)
    return np.array([lab8[0] * 100 / 255, lab8[1] - 128, lab8[2] - 128], np.float32)


def delta_e(lab8_a, lab8_b) -> float:
    return float(np.linalg.norm(to_cielab(lab8_a) - to_cielab(lab8_b)))


def ink_stats(img: np.ndarray, box, text: str | None = None) -> dict | None:
    """Measure the lettering inside one variable region: height, vertical position,
    stroke thickness, colour, letter width and the paper colour behind it."""
    crop, _ = _crop(img, box)
    ch, cw = crop.shape[:2]
    H = img.shape[0]
    if ch < 6 or cw < 6:
        return None
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    band = max(2, min(ch, cw) // 12)
    ring = np.concatenate([lab[:band].reshape(-1, 3), lab[-band:].reshape(-1, 3),
                           lab[:, :band].reshape(-1, 3), lab[:, -band:].reshape(-1, 3)])
    bg = np.median(ring, axis=0)
    dist = np.sqrt(((lab - bg) ** 2 * np.array([1.0, 1.6, 1.6])).sum(-1))
    ink = (dist > 45).astype(np.uint8)
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    for i in range(1, n):  # drop underlines, frame lines and specks
        x, y, bw, bh, area = stats[i]
        if (bh <= max(4, ch * 0.08) and bw > cw * 0.25) or area < 6:
            ink[labels == i] = 0
    if ink.sum() < 25:
        return {"empty": True}
    # keep only the main line of lettering (the band of rows with the most ink), so
    # bits of neighbouring lines that fall inside the region do not skew the stats
    rows = ink.sum(1)
    on = rows > max(2, 0.01 * cw)
    bands, start = [], None
    for i, v in enumerate(list(on) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            bands.append((rows[start:i].sum(), start, i))
            start = None
    if bands:
        _, b0, b1 = max(bands)
        gap = max(2, (b1 - b0) // 6)  # allow descenders/dots separated by a small gap
        merged = [b for b in bands if b[1] >= b0 - gap and b[2] <= b1 + gap]
        b0, b1 = min(b[1] for b in merged), max(b[2] for b in merged)
        keep = np.zeros_like(ink)
        keep[b0:b1] = ink[b0:b1]
        ink = keep
    ys, xs = np.nonzero(ink)
    y0, y1 = np.percentile(ys, 2), np.percentile(ys, 98)
    x0, x1 = np.percentile(xs, 1), np.percentile(xs, 99)
    th = max(1.0, y1 - y0)
    dt = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
    stroke = float(4 * dt[ink > 0].mean())
    colour = np.median(lab[ink > 0], axis=0)
    # paper colour right behind the letters vs. the region's outer ring
    iy0, iy1 = int(max(0, y0 - 0.3 * th)), int(min(ch, y1 + 0.3 * th))
    ix0, ix1 = int(max(0, x0 - 0.05 * cw)), int(min(cw, x1 + 0.05 * cw))
    inner = lab[iy0:iy1, ix0:ix1][ink[iy0:iy1, ix0:ix1] == 0]
    inner_bg = np.median(inner, axis=0) if inner.size else bg
    letters = len([c for c in (text or "") if c.isalnum()])
    return {
        "empty": False,
        "height": th / H,
        "cy": (box[1] * H + (y0 + y1) / 2) / H,
        "stroke": stroke / th,
        "colour": colour.tolist(),
        "char_aspect": ((x1 - x0) / max(letters, 1)) / th if letters >= 3 else None,
        "bg": bg.tolist(),
        "patch": delta_e(inner_bg, bg),
        "coverage": float(ink.sum()) / (ch * cw),
    }
