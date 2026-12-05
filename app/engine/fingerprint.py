"""Learn an event's *fingerprint* from a few genuine certificates.

No neural network is trained: with three or four genuine samples and no fakes to
learn from, that would not generalise. Instead the samples are lined up and
compared with each other:

* whatever is identical in all of them (logos, title, wording, dates,
  signatures, layout) becomes the **fixed design** that every submission must
  reproduce exactly;
* whatever differs between them (names, USNs) becomes the **variable fields**,
  for which only the *style* is learned: font, size, stroke, colour, position;
* the files themselves give a **metadata profile** (which software made them,
  which fonts, page size, whether they have a text layer...);
* OCR gives the **expected wording**.

Everything is stored as plain files (PNG + JSON) so judges can inspect it."""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import imagehash
import numpy as np
from PIL import Image

from . import align as al
from . import metadata as md
from .ingest import NORM_LONG, OCR_LONG, Document
from .ocr import ocr_region
from .util import (USN_RE, canon, find_usn, multiset_intersection, name_from_filename,
                   name_match, name_tokens, ratio, to_jsonable, tokens)
from .visual import (COMPARE_W, box_mask, changed_mask, diff_map, expand_box, ink_stats,
                     regions_from_mask)

FP_VERSION = 1
HIRES_SCALE = OCR_LONG / NORM_LONG


@dataclass
class Fingerprint:
    ref: np.ndarray                  # genuine reference design (BGR, NORM_LONG)
    var_mask: np.ndarray             # 255 where names/USNs vary
    match_img: np.ndarray            # small reference with variable fields painted out
    data: dict = field(default_factory=dict)
    _feats: tuple | None = None

    @property
    def feats(self):
        if self._feats is None:
            self._feats = al.features(self.ref)
        return self._feats

    @property
    def regions(self) -> list[list[float]]:
        return self.data["regions"]

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(folder / "reference.png"), self.ref)
        cv2.imwrite(str(folder / "variable_mask.png"), self.var_mask)
        cv2.imwrite(str(folder / "match.png"), self.match_img)
        (folder / "fingerprint.json").write_text(json.dumps(to_jsonable(self.data), indent=2))

    @classmethod
    def load(cls, folder: Path) -> "Fingerprint":
        return cls(ref=cv2.imread(str(folder / "reference.png")),
                   var_mask=cv2.imread(str(folder / "variable_mask.png"), cv2.IMREAD_GRAYSCALE),
                   match_img=cv2.imread(str(folder / "match.png")),
                   data=json.loads((folder / "fingerprint.json").read_text()))


# ---------------------------------------------------------------------------
def _map_box(box, src_shape, H, ref_shape):
    """Map a normalised box from a sample's frame into the reference frame."""
    h, w = src_shape[:2]
    Hr, Wr = ref_shape[:2]
    pts = np.float32([[box[0] * w, box[1] * h], [box[2] * w, box[1] * h],
                      [box[2] * w, box[3] * h], [box[0] * w, box[3] * h]]).reshape(-1, 1, 2)
    q = cv2.perspectiveTransform(pts, H).reshape(-1, 2)
    return [q[:, 0].min() / Wr, q[:, 1].min() / Hr, q[:, 0].max() / Wr, q[:, 1].max() / Hr]


def _inside(mask: np.ndarray, box) -> bool:
    h, w = mask.shape
    cx = int(min(w - 1, max(0, (box[0] + box[2]) / 2 * w)))
    cy = int(min(h - 1, max(0, (box[1] + box[3]) / 2 * h)))
    return mask[cy, cx] > 0


def infer_recipient(doc: Document) -> str:
    title = (doc.meta.get("title") or "").strip()
    if title and md._looks_like_person(title):
        return " ".join(w for w in title.replace("_", " ").split()
                        if w.lower() not in {"certificate", "-", "traitors", "participation",
                                             "mc", "orientation"})
    return name_from_filename(doc.filename)


def doc_tokens(doc: Document, H=None, ref_shape=None, var_mask=None, min_conf=55) -> Counter:
    """Wording of a certificate outside the variable fields (OCR based, so PDFs and
    screenshots of the same design produce comparable token counts)."""
    c = Counter()
    for w in doc.words:
        if w["conf"] < min_conf:
            continue
        box = w["box"]
        if H is not None:
            box = _map_box(box, doc.image.shape, H, ref_shape)
        if var_mask is not None and _inside(var_mask, box):
            continue
        c.update(tokens(w["text"]))
    return c


def build(docs: list[Document], recipient_names: list[str | None] | None = None,
          info: dict | None = None) -> Fingerprint:
    if not docs:
        raise ValueError("at least one genuine sample is needed")
    n = len(docs)
    names = [(recipient_names[i] if recipient_names and i < len(recipient_names)
              and recipient_names[i] else infer_recipient(docs[i])) for i in range(n)]
    order = sorted(range(n), key=lambda i: (docs[i].kind != "pdf", not docs[i].spans,
                                            -docs[i].image.shape[0] * docs[i].image.shape[1]))
    r = order[0]
    ref_doc = docs[r]
    ref = ref_doc.image
    Hh, Ww = ref.shape[:2]
    ref_feats = al.features(ref)

    aligns = {}
    for i, d in enumerate(docs):
        if i == r:
            aligns[i] = al.Alignment(ref.copy(), np.full((Hh, Ww), 255, np.uint8),
                                     np.eye(3), "identity", 0, 1.0)
            continue
        exact = (d.kind == "pdf" and ref_doc.kind == "pdf" and
                 abs(d.aspect - ref_doc.aspect) / ref_doc.aspect < 0.005)
        aligns[i] = al.align(d.image, ref, ref_feats, exact=exact)

    # 1) pixels that differ between genuine samples = variable fields ------------
    h_c = round(Hh * COMPARE_W / Ww)
    var_c = np.zeros((h_c, COMPARE_W), np.uint8)
    noise = []
    for i in range(n):
        if i == r:
            continue
        D = diff_map(ref, aligns[i].warped, aligns[i].coverage)
        var_c |= changed_mask(D, 40, min_area=30)
        noise.append(float(np.percentile(D, 99.5)))
    boxes = []
    n_c, _, stats, _ = cv2.connectedComponentsWithStats(var_c, connectivity=8)
    for j in range(1, n_c):
        x, y, bw, bh, area = stats[j]
        if area >= 25:
            boxes.append([x / COMPARE_W, y / h_c, (x + bw) / COMPARE_W, (y + bh) / h_c])

    # 2) text spans / OCR words that hold a recipient's name or a USN -----------
    for i, d in enumerate(docs):
        nt = name_tokens(names[i])
        cands = [(s["text"], s["box"]) for s in d.spans] + \
                [(w["text"], w["box"]) for w in d.words if w["conf"] > 20]
        for text, box in cands:
            toks = name_tokens(text)
            hit = USN_RE.search(text.upper()) or (nt and toks and any(
                max(ratio(t, u) for u in nt) >= 0.8 for t in toks if len(t) >= 3))
            if hit:
                boxes.append(_map_box(box, d.image.shape, aligns[i].H, ref.shape)
                             if i != r else box)
    # PDF spans whose text is not shared by every sample are variable too
    pdf_docs = [i for i in range(n) if docs[i].spans]
    if len(pdf_docs) > 1:
        texts = [Counter(s["text"] for s in docs[i].spans) for i in pdf_docs]
        shared = multiset_intersection(texts)
        for i in pdf_docs:
            for s in docs[i].spans:
                if shared[s["text"]] == 0:
                    boxes.append(_map_box(s["box"], docs[i].image.shape, aligns[i].H, ref.shape)
                                 if i != r else s["box"])

    grown = [expand_box(b, (b[3] - b[1]) > 0.03) for b in boxes]
    raw_mask = box_mask(ref.shape, grown)
    regions = regions_from_mask(raw_mask)
    var_mask = box_mask(ref.shape, regions)

    # 3) expected wording ---------------------------------------------------------
    per_doc = []
    for i, d in enumerate(docs):
        per_doc.append(doc_tokens(d, None if i == r else aligns[i].H, ref.shape, var_mask,
                                  min_conf=55 if n > 1 else 70))
    static = multiset_intersection(per_doc) if n > 1 else per_doc[0]
    static_pos: dict[str, list] = {}
    for w in ref_doc.words:
        if w["conf"] < 50 or _inside(var_mask, w["box"]):
            continue
        for t in tokens(w["text"]):
            static_pos.setdefault(canon(t), []).append([round(v, 4) for v in w["box"]])
    name_vocab = {t for nm in names for t in name_tokens(nm)}
    for t in list(static):
        if t in name_vocab or find_usn(t):
            del static[t]

    # 4) style of the variable fields ---------------------------------------------
    region_stats = [[] for _ in regions]
    for i, d in enumerate(docs):
        warped = aligns[i].warped
        if i == r or aligns[i].method == "identity":
            hires = cv2.resize(d.hires, (round(Ww * HIRES_SCALE), round(Hh * HIRES_SCALE)))
        else:
            hires = al.warp_hires(d.hires, d.image.shape, ref.shape, aligns[i].H, HIRES_SCALE)
        for k, reg in enumerate(regions):
            text, conf, full = ocr_region(hires, reg)
            st = ink_stats(warped, reg, text if conf >= 75 else None)
            if st and not st.get("empty"):
                st["text"] = text
                st["full"] = full
                st["conf"] = conf
                region_stats[k].append(st)
    name_style = {"regions": []}
    for k, sts in enumerate(region_stats):
        if not sts:
            name_style["regions"].append(None)
            continue

        def agg(key):
            vals = [s[key] for s in sts if s.get(key) is not None]
            if not vals:
                return None
            return {"median": float(np.median(vals)), "spread": float(np.ptp(vals))}
        is_text = any(sum(c.isalpha() for c in s.get("full", "")) >= 3 and s.get("conf", 0) >= 45
                      for s in sts)
        if not is_text:  # decoration that merely differs between samples: mask it, don't style-check it
            name_style["regions"].append(None)
            continue
        vocab = {t for nm in names for t in name_tokens(nm)}

        def words_of(st):
            return {t for t in tokens(st.get("full", "")) if t.isalpha() and len(t) >= 3
                    and t not in vocab and not find_usn(t)}
        confident = [st for st in sts if st.get("conf", 0) >= (55 if len(sts) > 1 else 75)]
        rw = set.intersection(*(words_of(st) for st in confident)) if confident else set()
        punct = (set.intersection(*({c for c in st.get("full", "") if c in "()[]:"} for st in sts))
                 if len(sts) > 1 else set())
        name_style["regions"].append({
            "words": sorted(rw), "punct": sorted(punct),
            "height": agg("height"), "cy": agg("cy"), "stroke": agg("stroke"),
            "char_aspect": agg("char_aspect"), "patch": agg("patch"),
            "colour": np.median([s["colour"] for s in sts], axis=0).tolist(),
            "colour_spread": float(max(np.ptp([s["colour"][c] for s in sts]) for c in range(3))),
            "samples": len(sts), "texts": [s["text"] for s in sts],
        })
    fonts = Counter()
    sizes, colours = [], []
    for i in pdf_docs:
        for s in docs[i].spans:
            b = _map_box(s["box"], docs[i].image.shape, aligns[i].H, ref.shape) if i != r else s["box"]
            if _inside(var_mask, b):
                fonts[s["font"]] += 1
                sizes.append(s["size"])
                colours.append(s["color"])
    text_regs = [(k, r["height"]["median"]) for k, r in enumerate(name_style["regions"])
                 if r and r.get("height")]
    name_style["primary"] = max(text_regs, key=lambda t: t[1])[0] if text_regs else None
    name_style["pdf"] = {"fonts": dict(fonts), "sizes": sorted(set(sizes)),
                         "colours": sorted(set(colours))} if fonts else None

    # 5) small picture used to recognise the design ---------------------------------
    small = cv2.resize(ref, (400, round(400 * Hh / Ww)), interpolation=cv2.INTER_AREA)
    msmall = cv2.resize(var_mask, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST)
    match_img = cv2.inpaint(small, msmall, 5, cv2.INPAINT_TELEA)
    phash = str(imagehash.phash(Image.fromarray(cv2.cvtColor(match_img, cv2.COLOR_BGR2RGB)),
                                hash_size=16))
    hsv = cv2.cvtColor(ref, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    hist = (hist / max(hist.sum(), 1)).flatten().tolist()

    data = {
        "version": FP_VERSION,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "info": info or {},
        "samples": [{"filename": d.filename, "sha256": d.sha256, "kind": d.kind,
                     "recipient": names[i], "alignment": aligns[i].method}
                    for i, d in enumerate(docs)],
        "reference_sample": ref_doc.filename,
        "ref_kind": ref_doc.kind,
        "ref_aspect": ref_doc.aspect,
        "ref_page_size": ref_doc.meta.get("page_size"),
        "regions": regions,
        "fixed_area": float(1 - (var_mask > 0).mean()),
        "noise_threshold": float(np.clip(max(noise) * 1.2 if noise else 30, 30, 70)),
        "static_tokens": dict(static),
        "static_positions": {canon(t): static_pos[canon(t)][:4] for t in static if canon(t) in static_pos},
        "match_tokens": sorted({t for t in static if len(t) >= 3 and not t.isdigit()}),
        "name_style": name_style,
        "meta_profile": md.learn_profile([d.meta for d in docs], names),
        "phash": phash,
        "hist": hist,
        "recipients": names,
    }
    return Fingerprint(ref=ref, var_mask=var_mask, match_img=match_img, data=data)


def preview(fp: Fingerprint) -> np.ndarray:
    """Reference design with the learned variable fields shaded in amber, so a club
    head (or a judge) can see exactly what the app will and will not compare."""
    img = fp.ref.copy()
    overlay = img.copy()
    overlay[fp.var_mask > 0] = (0, 190, 255)
    img = cv2.addWeighted(overlay, 0.35, img, 0.65, 0)
    h, w = img.shape[:2]
    for b in fp.regions:
        cv2.rectangle(img, (int(b[0] * w), int(b[1] * h)), (int(b[2] * w), int(b[3] * h)),
                      (0, 140, 255), 3)
    return img
