"""Work out which registered event a submitted certificate belongs to.

A teacher uploads a whole class's certificates in one go, from many different
events, so the app has to recognise each one. Four signals are combined:

* wording   - how many of the event's distinctive words appear (weighted so that
              words shared by many events, like 'OSCode Week', count less);
* look      - perceptual hash of the design with the name area painted out;
* colours   - hue/saturation histogram;
* geometry  - how many SIFT keypoints line up with the reference design.
"""
from __future__ import annotations

import math
from collections import Counter

import cv2
import imagehash
import numpy as np
from PIL import Image

from . import align as al
from .fingerprint import Fingerprint
from .ingest import Document
from .util import STOPWORDS, fuzzy_in, tokens


def _hist(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    return (h / max(h.sum(), 1)).astype(np.float32)


def identify(doc: Document, fps: dict[int, Fingerprint], top_k: int = 3) -> dict:
    if not fps:
        return {"event_id": None, "confidence": 0.0, "candidates": [], "alignment": None}
    sub_tokens = set(tokens(doc.text))
    df = Counter()
    for fp in fps.values():
        df.update(set(fp.data["match_tokens"]))
    N = len(fps)
    sub_hist = _hist(doc.image)
    cands = []
    for eid, fp in fps.items():
        weights = {t: math.log(1 + N / df[t]) for t in fp.data["match_tokens"] if t not in STOPWORDS}
        total = sum(weights.values())
        text = (sum(w for t, w in weights.items() if fuzzy_in(t, sub_tokens, 0.8)) / total
                if total else 0.0)
        mh, mw = fp.match_img.shape[:2]
        small = cv2.resize(doc.image, (mw, mh), interpolation=cv2.INTER_AREA)
        ms = cv2.resize(fp.var_mask, (mw, mh), interpolation=cv2.INTER_NEAREST) > 0
        small[ms] = fp.match_img[ms]
        ph = imagehash.phash(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)), hash_size=16)
        sim = 1 - (ph - imagehash.hex_to_hash(fp.data["phash"])) / 256
        look = float(np.clip((sim - 0.55) / 0.4, 0, 1))
        hist = float(np.clip(cv2.compareHist(sub_hist, np.float32(fp.data["hist"]).reshape(16, 8),
                                             cv2.HISTCMP_CORREL), 0, 1))
        aspect = math.exp(-abs(math.log(doc.aspect / fp.data["ref_aspect"])) * 6)
        pre = 0.45 * text + 0.30 * look + 0.15 * hist + 0.10 * aspect
        cands.append({"event_id": eid, "text": round(text, 3), "look": round(look, 3),
                      "colour": round(hist, 3), "aspect": round(aspect, 3), "pre": pre})
    cands.sort(key=lambda c: -c["pre"])
    best, best_align = None, None
    for c in cands[:top_k]:
        fp = fps[c["event_id"]]
        exact = (doc.kind == "pdf" and fp.data["ref_kind"] == "pdf" and bool(doc.spans)
                 and abs(doc.aspect - fp.data["ref_aspect"]) / fp.data["ref_aspect"] < 0.005)
        A = al.align(doc.image, fp.ref, fp.feats, exact=exact)
        geo = 1.0 if A.method == "identity" else (min(1.0, A.inliers / 150) if A.method != "resize" else 0.0)
        if exact and c["look"] < 0.5:
            geo = 0.5 * geo
        c["geometry"] = round(geo, 3)
        c["score"] = round(0.35 * c["text"] + 0.20 * c["look"] + 0.10 * c["colour"]
                           + 0.05 * c["aspect"] + 0.30 * geo, 3)
        if best is None or c["score"] > best["score"]:
            best, best_align = c, A
    for c in cands:
        c.pop("pre", None)
    # a design is "unique" when no other registered event shares it (same look and geometry)
    lookalikes = [c for c in cands[:top_k] if c is not best and c.get("geometry", 0) >= 0.5
                  and c["look"] >= 0.5]
    ok = best is not None and best["score"] >= 0.45 and (
        (best["text"] >= 0.35 and best["geometry"] >= 0.2) or best["text"] >= 0.65
        # blurry copies: OCR fails, but a strong, unambiguous design match is enough
        or (best["geometry"] >= 0.6 and best["look"] >= 0.6 and not lookalikes and best["text"] >= 0.05))
    near = None
    if not ok and best is not None and best["geometry"] >= 0.5 and best["look"] >= 0.5:
        near = best["event_id"]  # same design, different wording
    return {"event_id": best["event_id"] if ok else None,
            "confidence": best["score"] if best else 0.0,
            "candidates": cands[:5], "alignment": best_align if ok else None,
            "same_design_as": near}
