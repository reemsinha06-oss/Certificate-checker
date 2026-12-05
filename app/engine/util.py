"""Small helpers shared by the detection engine: hashing, tokenising text,
fuzzy name matching and image encoding."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

import cv2
import numpy as np

# VTU-style university seat numbers, e.g. 1AB23CD456, 1AB23CD456-T, "1AB 23CD 456 T".
# Certificates set in small-caps fonts often turn the leading "1" into an "I".
USN_RE = re.compile(r"\b[1I][A-Z]{2}\s?\d{2}\s?[A-Z]{2}\s?\d{3}(?:\s?-?\s?T)?\b", re.I)

# Words that appear on almost every certificate. They carry no information about
# *which* event a certificate belongs to, so event matching ignores them.
STOPWORDS = {
    "the", "and", "of", "to", "in", "for", "by", "on", "at", "is", "this", "that", "a", "an",
    "certificate", "participation", "presented", "proudly", "awarded", "certify", "has",
    "participated", "participating", "held", "organized", "organised", "collaboration",
    "with", "their", "your", "you", "be", "can", "used", "claim", "from", "as", "part",
    "bmsce", "bms", "college", "engineering", "bengaluru", "bangalore", "student", "chapter",
    "dr", "faculty", "coordinator", "advisor", "chairperson", "vice", "chair", "hod",
}

GENERIC_FILENAME_WORDS = {
    "certificate", "cert", "certificates", "participation", "pdf", "jpg", "jpeg", "png",
    "final", "copy", "scan", "img", "image", "photo", "workshop", "orientation", "event",
    "mc", "p2p", "traitors", "the", "of",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return (text.replace("’", "'").replace("‘", "'")
            .replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-"))


def tokens(text: str) -> list[str]:
    """Lower-case word tokens, keeping things like '2026-27', '24th', '1ab23cd456'."""
    out = []
    for t in re.findall(r"[a-z0-9][a-z0-9'\-.]*[a-z0-9]|[a-z0-9]", norm_text(text).lower()):
        t = t.strip(".-'")
        if len(t) >= 2 or t.isdigit():
            out.append(t)
    return out


def canon(t: str) -> str:
    """'24th' -> '24' so ordinals compare equal however OCR splits the suffix."""
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)", t)
    return m.group(1) if m else t


def ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def fuzzy_in(tok: str, pool, threshold: float = 0.8) -> bool:
    if tok in pool:
        return True
    if len(tok) < 4:
        return False
    return any(abs(len(p) - len(tok)) <= 2 and ratio(tok, p) >= threshold for p in pool)


def clean_name(text: str) -> str:
    text = USN_RE.sub(" ", norm_text(text))
    text = re.sub(r"[^A-Za-z .]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def name_tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z]+", clean_name(name).lower()) if len(t) >= 2]


def name_match(a: str, b: str) -> float:
    """How well name *a* is contained in text *b* (0..1), tolerant to spelling slips
    (Agarwal/Agrawal, Srinivas/Shrinivas) and to b containing extra words."""
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return 0.0
    hits = 0.0
    for t in ta:
        best = max(ratio(t, u) for u in tb)
        hits += 1.0 if best >= 0.8 else (0.5 if best >= 0.65 else 0.0)
    return hits / len(ta)


def name_from_filename(filename: str) -> str:
    """Best-effort student name from an upload's file name.
    'Certificate_-_Asha_Rao.pdf' -> 'Asha Rao'."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", filename)
    stem = re.sub(r"^[0-9a-f]{8}-", "", stem)              # upload prefixes like 37f1551c-
    words = re.split(r"[\s_\-.()]+", stem)
    keep, seen = [], set()
    for w in words:  # 'Asha Rao_Asha_Rao_cert.pdf' (folder + file name) -> 'Asha Rao'
        if w and w.isalpha() and w.lower() not in GENERIC_FILENAME_WORDS and w.lower() not in seen:
            keep.append(w)
            seen.add(w.lower())
    return " ".join(keep).strip()


def find_usn(text: str) -> str | None:
    m = USN_RE.search(norm_text(text).upper())
    if not m:
        return None
    u = re.sub(r"\s|-", "", m.group(0)).upper()
    if u.startswith("I"):
        u = "1" + u[1:]
    return u


def multiset_intersection(counters: list[Counter]) -> Counter:
    if not counters:
        return Counter()
    out = counters[0].copy()
    for c in counters[1:]:
        out &= c
    return out


def encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("could not encode image")
    return buf.tobytes()


def decode_image(data: bytes, flags=cv2.IMREAD_UNCHANGED) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(data, np.uint8), flags)


def to_jsonable(obj):
    """Convert numpy scalars/arrays inside nested structures to plain Python."""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj
