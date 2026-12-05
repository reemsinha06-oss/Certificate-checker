"""Compare one submitted certificate against an event's fingerprint.

Produces *flags* (each with a weight, a plain-English explanation and the boxes
to draw on the evidence image), plus the name/USN read off the certificate."""
from __future__ import annotations

import re
from collections import Counter

import cv2
import numpy as np

from . import align as al
from .fingerprint import HIRES_SCALE, Fingerprint, _inside, _map_box
from .ingest import Document
from .metadata import flag
from .ocr import ocr_region
from .util import canon, clean_name, find_usn, fuzzy_in, ratio, tokens
from .visual import COMPARE_W, boxes_of, changed_mask, delta_e, diff_map, ink_stats

LOW_RES_PX = 1000     # below this, wording checks are unreliable (blurry screenshots)
TINY_PX = 800         # below this, lettering-style checks are skipped too


_canon = canon


def _ocr_variants(a: str, b: str) -> bool:
    """True when two words are probably the same word read differently by OCR
    (merged/split words, dropped initials: 'dr.gururaja' vs 'gururajahs')."""
    from difflib import SequenceMatcher
    x, y = re.sub(r"[^a-z]", "", a), re.sub(r"[^a-z]", "", b)
    if not x or not y:
        return True
    m = SequenceMatcher(None, x, y).find_longest_match(0, len(x), 0, len(y))
    return m.size >= 0.7 * min(len(x), len(y))


def _digits(t: str) -> str:
    return "".join(c for c in t if c.isdigit())


def _near(a, b, dx=0.045, dy=0.025) -> bool:
    ax, ay = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    bx, by = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return abs(ax - bx) <= dx + (a[2] - a[0]) / 2 and abs(ay - by) <= dy


def _sub_words_in_ref(doc: Document, A: al.Alignment, ref_shape) -> list[dict]:
    out = []
    for w in doc.words:
        box = w["box"] if A.method in ("identity", "resize") else _map_box(
            w["box"], doc.image.shape, A.H, ref_shape)
        out.append({**w, "rbox": box})
    return out


def text_changes(doc: Document, fp: Fingerprint, A: al.Alignment) -> tuple[list[dict], dict]:
    """Expected wording (dates, event name, organiser...) versus what is printed.

    A word only counts as *changed* if, at the very spot where every genuine copy
    prints it, the submission confidently prints something else. This keeps OCR
    slips and reflowed lines from being reported as edits."""
    static = Counter(fp.data["static_tokens"])
    positions = fp.data.get("static_positions", {})
    if not static:
        return [], {}
    words = _sub_words_in_ref(doc, A, fp.ref.shape) if A.method != "resize" else []
    sub = Counter()
    for w in doc.words:
        if w["conf"] >= 40:
            sub.update(_canon(t) for t in tokens(w["text"]))
    for s in doc.spans:
        for t in tokens(s["text"]):
            if _canon(t) not in sub:
                sub[_canon(t)] += 1
    pool = set(sub)
    missing = [t for t in static if _canon(t) not in sub and not fuzzy_in(_canon(t), pool, 0.8)]

    changes = []
    if words:
        for m in missing:
            cm = _canon(m)
            for pbox in positions.get(cm, [])[:2]:
                here = [w for w in words if _near(pbox, w["rbox"])
                        and w["conf"] >= (45 if _digits(cm) else 85)]
                cands = [_canon(t) for w in here for t in tokens(w["text"])]
                if _digits(cm):
                    alt = [c for c in cands if _digits(c) and _digits(c) != _digits(cm)
                           and len(_digits(c)) == len(_digits(cm))]
                    if alt:
                        changes.append((m, alt[0]))
                        break
                elif len(cm) >= 4 and cm.isalpha():
                    alt = [c for c in cands if c.isalpha() and len(c) >= 4 and 0.5 <= ratio(cm, c) < 0.85
                           and not _ocr_variants(cm, c)]
                    if alt:
                        changes.append((m, alt[0]))
                        break
    flags = []
    num = [c for c in changes if _digits(c[0])]
    wrd = [c for c in changes if not _digits(c[0])]
    if num:
        pretty = ", ".join(f"“{a}” → “{b}”" for a, b in num[:4])
        flags.append(flag("TEXT_NUMBER_CHANGED", "high", 40, "A date or number was changed",
                          "At the spot where every genuine certificate for this event prints the first "
                          f"value, this one prints the second: {pretty}.", "text"))
    if wrd:
        pretty = ", ".join(f"“{a}” → “{b}”" for a, b in wrd[:4])
        flags.append(flag("TEXT_WORD_CHANGED", "medium", 25, "Wording differs from the genuine certificate",
                          f"Words that differ from every genuine copy, in the same place: {pretty}.", "text"))
    content = [t for t in static if len(t) >= 3]
    miss_frac = (len([t for t in missing if len(t) >= 3]) / len(content)) if content else 0
    if miss_frac > 0.4 and len(content) >= 8 and sum(sub.values()) >= 10:
        flags.append(flag("TEXT_MISSING", "medium", 20, "Much of the expected wording is missing",
                          f"About {miss_frac:.0%} of the words printed on every genuine certificate could not "
                          f"be found (e.g. {', '.join(missing[:6])}).", "text"))
    return flags, {"missing": missing[:30], "changes": changes, "missing_fraction": round(miss_frac, 3)}


def _style_issues(st: dict | None, prof: dict | None) -> list[str]:
    if not st or not prof:
        return []
    if st.get("empty"):
        return ["the name area is blank"]
    issues = []

    def rel(key, tol_min):
        p = prof.get(key)
        if not p or st.get(key) is None or p["median"] <= 0:
            return None
        r = st[key] / p["median"]
        tol = max(tol_min, 1.5 * p["spread"] / p["median"])
        return r if abs(r - 1) > tol else None

    r = rel("height", 0.2)
    if r:
        issues.append(f"letters are {'taller' if r > 1 else 'shorter'} ({r:.0%} of genuine)")
    r = rel("stroke", 0.3)
    if r:
        issues.append(f"strokes are {'bolder' if r > 1 else 'thinner'} ({r:.0%} of genuine)")
    r = rel("char_aspect", 0.25)
    if r:
        issues.append(f"letters are {'wider' if r > 1 else 'narrower'} — a different font")
    de = delta_e(st["colour"], prof["colour"])
    if de > max(22.0, prof.get("colour_spread", 0) * 0.6):
        issues.append(f"ink colour differs (ΔE {de:.0f})")
    cy = prof.get("cy")
    if cy and abs(st["cy"] - cy["median"]) > max(0.012, 1.5 * cy["spread"]):
        issues.append("sits higher or lower than on genuine copies")
    return issues


def compare(doc: Document, fp: Fingerprint, alignment: al.Alignment | None = None) -> dict:
    ref = fp.ref
    Hh, Ww = ref.shape[:2]
    exact = (doc.kind == "pdf" and fp.data["ref_kind"] == "pdf" and bool(doc.spans)
             and abs(doc.aspect - fp.data["ref_aspect"]) / fp.data["ref_aspect"] < 0.005)
    A = alignment or al.align(doc.image, ref, fp.feats, exact=exact)
    flags: list[dict] = []
    low_res = doc.source_px < LOW_RES_PX
    tiny = doc.source_px < TINY_PX
    if A.method == "resize":
        flags.append(flag("ALIGN_WEAK", "info", 0, "Could not line it up precisely",
                          "The certificate could not be matched point-by-point with the genuine design, "
                          "so pixel checks were skipped.", "visual"))
    if low_res:
        flags.append(flag("LOW_RES", "info", 0, "Low-resolution copy",
                          f"Only {doc.source_px} px across, so wording and lettering checks are limited. "
                          "Ask for the original file.", "visual"))

    # --- 1. fixed design --------------------------------------------------------
    h_c = round(Hh * COMPARE_W / Ww)
    varc = cv2.resize(fp.var_mask, (COMPARE_W, h_c), interpolation=cv2.INTER_NEAREST)
    varc = cv2.dilate(varc, np.ones((5, 5), np.uint8))
    covc = cv2.resize(A.coverage, (COMPARE_W, h_c), interpolation=cv2.INTER_NEAREST)
    changed_boxes, frac = [], 0.0
    if A.method != "resize":
        D = diff_map(ref, A.warped, A.coverage)
        D[varc > 0] = 0
        thr = fp.data["noise_threshold"] if exact else max(fp.data["noise_threshold"], 48)
        if low_res:
            thr += 12
        cm = changed_mask(D, thr, min_area=45 if exact else 70)
        fixed = (varc == 0) & (covc > 0)
        frac = float(cm[fixed].sum() / max(fixed.sum(), 1))
        changed_boxes = boxes_of(cm)
        if frac > 0.0015 and changed_boxes:
            if frac > 0.06:
                flags.append(flag("DESIGN_RECREATED", "high", 55, "The whole design differs",
                                  f"{frac:.1%} of the parts that are identical on every genuine certificate "
                                  "look different here (logos, wording, signatures). The certificate was most "
                                  "likely recreated or regenerated, e.g. with an AI image tool.", "visual",
                                  changed_boxes))
            else:
                flags.append(flag("DESIGN_CHANGED", "high", 40 if frac > 0.008 else 30,
                                  f"{len(changed_boxes)} spot(s) differ from the genuine design",
                                  "These areas are identical on every genuine certificate for this event but "
                                  "differ here (boxed in red).", "visual", changed_boxes))
        cov_frac = float((covc > 0).mean())
        if cov_frac < 0.8:
            flags.append(flag("CROPPED", "low", 10, "Part of the certificate is missing",
                              f"Only {cov_frac:.0%} of the genuine design is visible — the submission is "
                              "cropped or covered.", "visual"))

    # --- 2. wording --------------------------------------------------------------
    tinfo = {}
    if not low_res:
        tflags, tinfo = text_changes(doc, fp, A)
        flags += tflags

    # --- 3. variable fields ------------------------------------------------------
    pdf_prof = fp.data["name_style"].get("pdf")
    var_spans = []
    if doc.spans:
        for s in doc.spans:
            b = s["box"] if A.method in ("identity", "resize") else _map_box(
                s["box"], doc.image.shape, A.H, ref.shape)
            if _inside(fp.var_mask, b):
                var_spans.append(s)
    pdf_font_ok = False
    if pdf_prof and var_spans:
        foreign = [s for s in var_spans if s["font"] not in pdf_prof["fonts"]]
        if foreign:
            s = foreign[0]
            flags.append(flag("NAME_FONT", "high", 40, "Name typed in a different font",
                              f"“{s['text']}” is set in {s['font']} at {s['size']:g} pt. Genuine "
                              f"certificates for this event use {', '.join(pdf_prof['fonts'])} at "
                              f"{', '.join(f'{x:g}' for x in pdf_prof['sizes'][:4])} pt.", "name",
                              [fp.regions[0]] if fp.regions else []))
        elif pdf_prof["sizes"] and not any(
                any(abs(s["size"] - z) / z <= 0.08 for z in pdf_prof["sizes"]) for s in var_spans):
            flags.append(flag("NAME_SIZE", "medium", 20, "Name printed at a different size",
                              f"Name is {var_spans[0]['size']:g} pt; genuine copies use "
                              f"{', '.join(f'{x:g}' for x in pdf_prof['sizes'][:4])} pt.", "name"))
        else:
            pdf_font_ok = True

    if A.method in ("identity", "resize"):
        hires = cv2.resize(doc.hires, (round(Ww * HIRES_SCALE), round(Hh * HIRES_SCALE)))
    else:
        hires = al.warp_hires(doc.hires, doc.image.shape, ref.shape, A.H, HIRES_SCALE)
    reads, style_boxes, style_notes = [], [], []
    regions_prof = fp.data["name_style"]["regions"]
    for k, reg in enumerate(fp.regions):
        prof = regions_prof[k] if k < len(regions_prof) else None
        if prof is None:
            continue
        text, conf, full = ocr_region(hires, reg)
        st = ink_stats(A.warped, reg, text if conf >= 75 else None) if A.method != "resize" else None
        reads.append({"box": reg, "text": text, "conf": round(conf, 1),
                      "height": (st or {}).get("height", 0)})
        if tiny or pdf_font_ok or not st:
            continue
        if not st.get("empty") and prof.get("patch"):
            base = prof["patch"]["median"]
            if st["patch"] > 9 and st["patch"] - base > 7:
                flags.append(flag("BACKGROUND_PATCH", "high", 30, "A patch sits behind the name",
                                  f"The paper colour right behind the lettering differs from its surroundings "
                                  f"(ΔE {st['patch']:.0f}, genuine ≈{base:.0f}): the original text "
                                  "was probably covered with a box and retyped.", "name", [reg]))
        issues = _style_issues(st, prof)
        is_primary = k == fp.data["name_style"].get("primary")
        if issues and "blank" in issues[0] and not is_primary:
            issues = []
        sub_words = set(tokens(full))
        missing_words = [w for w in prof.get("words", []) if not fuzzy_in(w, sub_words, 0.8)]
        if prof.get("words") and (len(missing_words) >= 2 or
                                  (len(missing_words) == 1 and len(prof["words"]) <= 2)) and not tiny:
            issues.append("the words printed around it differ (genuine copies also print "
                          + ", ".join(f"\u201c{w}\u201d" for w in missing_words[:4]) + ")")
        gone = [c for c in prof.get("punct", []) if c not in full]
        if gone and full and not tiny:
            issues.append("its format differs (genuine copies print " + " ".join(gone) + " around it)")
        if issues and (len(issues) >= 2 or "blank" in issues[0] or "words printed" in issues[-1]):
            style_boxes.append(reg)
            style_notes.append((text, issues))
    if style_notes:
        text, issues = max(style_notes, key=lambda t: len(t[1]))
        if len(issues) == 1 and "words printed" in issues[0]:
            flags.append(flag("NAME_LINE_WORDING", "medium", 30, "Wording around the name differs",
                              "On every genuine certificate the name sits inside the same sentence; here "
                              + issues[0] + (f": \u201c{text.strip()}\u201d." if text.strip() else "."),
                              "name", style_boxes))
            style_notes = []
    if style_notes:
        text, issues = max(style_notes, key=lambda t: len(t[1]))
        flags.append(flag("NAME_STYLE", "high" if len(issues) >= 3 else "medium",
                          min(40, 22 + 6 * len(issues)), "Name doesn't match the genuine lettering",
                          ("Compared with the genuine certificates, the variable text "
                           + (f"(“{text.strip()}”) " if text.strip() else "") + "differs: "
                           + "; ".join(issues) + "."), "name", style_boxes))

    # --- the name and USN as printed --------------------------------------------
    if var_spans:
        big = max(s["size"] for s in var_spans)
        raw_name = " ".join(s["text"] for s in var_spans if s["size"] >= 0.8 * big)
    else:
        cands = [r for r in reads if sum(c.isalpha() for c in r["text"]) >= 3]
        cands.sort(key=lambda r: -r["height"])
        raw_name = cands[0]["text"] if cands else ""
    usn = (find_usn(" ".join(s["text"] for s in var_spans)) or
           find_usn(" ".join(r["text"] for r in reads)) or find_usn(doc.text))
    name = clean_name(raw_name)
    name = re.sub(r"\b(?:USN|Usn|Bearing|and the)\b", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")

    return {
        "flags": flags,
        "name": name or None,
        "usn": usn,
        "alignment": {"method": A.method, "inliers": A.inliers, "quality": round(A.quality, 2)},
        "changed_fraction": round(frac, 4),
        "changed_boxes": changed_boxes,
        "style_boxes": style_boxes,
        "region_reads": reads,
        "text": tinfo,
        "aligned": A.warped,
    }
