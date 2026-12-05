"""The verification pipeline, independent of the web layer:

    file -> Document -> (QR?) -> which event? -> compare with fingerprint
         -> metadata forensics -> name vs. submitter -> score -> evidence image
"""
from __future__ import annotations

import logging
import re
import json
import threading
from collections import defaultdict
from pathlib import Path

import cv2

from . import evidence, fingerprint, match, metadata, qrcodes
from .compare import compare
from .ingest import Document
from .metadata import flag
from .util import STOPWORDS, clean_name, encode_png, find_usn, name_match, tokens
from .verdict import VERDICTS, llm_explain, risk, summary, verdict

log = logging.getLogger("certiguard.pipeline")

VERDICT_COLOURS = {"consistent": (60, 150, 60), "review": (0, 150, 230),
                   "high_risk": (40, 40, 210), "unregistered": (110, 110, 110)}
NAMEY_STOP = STOPWORDS | {"appreciation", "achievement", "excellence", "merit", "award",
                          "winner", "this", "is", "presented", "given", "recognition"}


def guess_name(doc: Document, hint: str | None) -> str | None:
    """Name on a certificate we have no fingerprint for: the hinted student name if it is
    printed, else the tallest short line of capitalised words."""
    if hint and name_match(hint, doc.text) >= 0.75:
        return hint
    lines = defaultdict(list)
    for w in doc.words:
        if w["conf"] >= 50:
            lines[w["line"]].append(w)
    best = None
    for ws in lines.values():
        words = [w["text"] for w in ws]
        alpha = [x for x in words if re.fullmatch(r"[A-Za-z.]{2,}", x)]
        if not (1 < len(alpha) <= 4) or len(alpha) < len(words) - 1:
            continue
        if any(x.lower().strip(".") in NAMEY_STOP for x in alpha):
            continue
        height = sorted(w["box"][3] - w["box"][1] for w in ws)[len(ws) // 2]
        if best is None or height > best[0]:
            best = (height, " ".join(alpha))
    return clean_name(best[1]) if best else None


class Engine:
    def __init__(self, fp_root: Path, secret: bytes, settings=None):
        self.fp_root = Path(fp_root)
        self.secret = secret
        self.settings = settings
        self._fps: dict[int, fingerprint.Fingerprint] = {}
        self._names: dict[int, str] = {}
        self._lock = threading.RLock()

    # -- fingerprints -----------------------------------------------------------
    def folder(self, event_id: int) -> Path:
        return self.fp_root / str(event_id)

    def load(self, event_id: int, name: str) -> bool:
        f = self.folder(event_id)
        if not (f / "fingerprint.json").exists():
            return False
        with self._lock:
            self._fps[event_id] = fingerprint.Fingerprint.load(f)
            self._names[event_id] = name
        return True

    def forget(self, event_id: int) -> None:
        with self._lock:
            self._fps.pop(event_id, None)
            self._names.pop(event_id, None)

    def fingerprint(self, event_id: int) -> fingerprint.Fingerprint | None:
        return self._fps.get(event_id)

    def rename(self, event_id: int, name: str) -> None:
        with self._lock:
            if event_id in self._names:
                self._names[event_id] = name
        f = self.folder(event_id) / "fingerprint.json"
        if f.exists():
            data = json.loads(f.read_text())
            data.setdefault("info", {})["event"] = name
            f.write_text(json.dumps(data))

    def build(self, event_id: int, name: str, docs: list[Document],
              recipients: list[str | None] | None, info: dict) -> fingerprint.Fingerprint:
        fp = fingerprint.build(docs, recipients, info)
        fp.save(self.folder(event_id))
        cv2.imwrite(str(self.folder(event_id) / "preview.png"), fingerprint.preview(fp))
        with self._lock:
            self._fps[event_id] = fp
            self._names[event_id] = name
        return fp

    # -- verification -----------------------------------------------------------
    def verify(self, doc: Document, student_name: str | None = None, student_usn: str | None = None,
               student_source: str = "roster", redact: bool = False,
               explain: bool = True) -> tuple[dict, bytes, bytes]:
        """Check one certificate. Returns (result, evidence PNG, evidence PNG with names blurred)."""
        with self._lock:
            fps = dict(self._fps)
            names = dict(self._names)
        flags: list[dict] = []

        qr = qrcodes.check(qrcodes.read(doc.image), self.secret)
        forced = None
        if qr:
            if qr["valid"] and qr["event_id"] in fps:
                forced = qr["event_id"]
                flags.append(flag("QR_VALID", "info", 0, "Valid event QR code",
                                  f"Carries the signed QR code of {names[forced]}.", "qr"))
            else:
                flags.append(flag("QR_FORGED", "high", 60, "QR code was not issued by this system",
                                  "The certificate carries a CertiGuard-style QR code whose signature does "
                                  "not check out — it was made up or altered.", "qr"))

        if forced is not None:
            m = {"event_id": forced, "confidence": 1.0, "candidates": [], "alignment": None,
                 "same_design_as": None}
        else:
            m = match.identify(doc, fps)
        eid = m["event_id"]
        aligned = None
        comp = {}
        if eid is not None:
            fp = fps[eid]
            comp = compare(doc, fp, m["alignment"])
            flags += comp["flags"]
            name, usn = comp["name"], comp["usn"]
            aligned = comp.pop("aligned")
            profile = fp.data["meta_profile"]
        else:
            name = guess_name(doc, student_name)
            usn = find_usn(doc.text)
            profile = None

        flags += metadata.analyse(doc.meta, profile, name, student_name)

        if student_name:
            seen = max(name_match(student_name, name or ""), name_match(name or "", student_name))
            anywhere = name_match(student_name, doc.text)
            if seen < 0.5 and anywhere < 0.5:
                strong = student_source == "roster"
                if eid is not None and name:
                    flags.append(flag("NAME_MISMATCH", "high" if strong else "medium",
                                      45 if strong else 15, "Name doesn't match the student",
                                      f"Handed in by {student_name}"
                                      + (" (from the file name)" if not strong else "")
                                      + f", but the certificate is made out to {name}.", "identity"))
                else:
                    flags.append(flag("NAME_NOT_FOUND", "low", 10, "Student's name not found",
                                      f"Could not find {student_name} printed on this certificate. It may be "
                                      "handwritten or in a decorative font — check it by eye.", "identity"))
        if student_usn and usn:
            a = re.sub(r"[^0-9A-Z]", "", student_usn.upper()).rstrip("T")
            b = re.sub(r"[^0-9A-Z]", "", usn.upper()).rstrip("T")
            if a and b and a != b:
                flags.append(flag("USN_MISMATCH", "high", 40, "USN doesn't match the student",
                                  f"Roster USN is {student_usn}; the certificate shows {usn}.", "identity"))

        score = risk(flags)
        v = verdict(score, eid is not None)
        event_name = names.get(eid) if eid is not None else None
        near = names.get(m.get("same_design_as")) if m.get("same_design_as") is not None else None
        result = {
            "filename": doc.filename, "sha256": doc.sha256, "kind": doc.kind,
            "event_id": eid, "event_name": event_name,
            "match": {"confidence": m["confidence"], "candidates": [
                {**c, "event_name": names.get(c["event_id"])} for c in m["candidates"]],
                "same_design_as": near},
            "name": name, "usn": usn,
            "student_name": student_name, "student_usn": student_usn, "student_source": student_source,
            "verdict": v, "verdict_label": VERDICTS[v], "risk": score,
            "summary": summary(v, flags, event_name, name, near),
            "flags": sorted(flags, key=lambda f: -f["weight"]),
            "alignment": comp.get("alignment"), "changed_fraction": comp.get("changed_fraction"),
            "text_check": comp.get("text"), "regions_read": comp.get("region_reads"),
            "metadata": _trim_meta(doc.meta), "qr": qr, "rotation": doc.rotation,
        }
        result["explanation"] = (llm_explain(result, self.settings)
                                 if explain and self.settings is not None else None)
        label = f"{VERDICTS[v]} - risk {score}/100"
        pngs = []
        for blur in (False, True):
            if aligned is not None:
                fp = fps[eid]
                img = evidence.side_by_side(fp.ref, aligned, fp.regions, comp.get("changed_boxes", []),
                                            comp.get("style_boxes", []), label, VERDICT_COLOURS[v], blur)
            else:
                img = evidence.single(doc.image, label, VERDICT_COLOURS[v], blur)
            pngs.append(encode_png(img))
        return result, pngs[0], pngs[1]


def _trim_meta(meta: dict) -> dict:
    out = dict(meta)
    if "fonts" in out:
        out["fonts"] = [f["name"] for f in out["fonts"]]
    return out


def mark_duplicates(results: list[dict]) -> None:
    """Cross-file checks inside one batch: the same file handed in by two students,
    or two copies of one certificate."""
    by_hash = defaultdict(list)
    by_name = defaultdict(list)
    for r in results:
        if r.get("error"):
            continue
        by_hash[r["sha256"]].append(r)
        if r.get("event_id") is not None and r.get("name"):
            key = (r["event_id"], " ".join(sorted(tokens(r["name"]))))
            by_name[key].append(r)
    for group in by_hash.values():
        students = {(g.get("student_name") or g["filename"]).lower() for g in group}
        if len(group) > 1 and len(students) > 1:
            for g in group:
                others = [o["filename"] for o in group if o is not g]
                g["flags"].insert(0, flag("DUPLICATE_FILE", "high", 40, "Same file handed in twice",
                                          f"Byte-for-byte identical to {', '.join(others[:3])}.", "identity"))
    for group in by_name.values():
        if len(group) > 1:
            for g in group:
                others = [o["filename"] for o in group if o is not g]
                g["flags"].append(flag("DUPLICATE_CERT", "info", 0, "Same certificate appears twice",
                                       f"Also submitted as {', '.join(others[:3])}.", "identity"))
    for r in results:
        if r.get("error"):
            continue
        r["risk"] = risk(r["flags"])
        r["verdict"] = verdict(r["risk"], r["event_id"] is not None)
        r["verdict_label"] = VERDICTS[r["verdict"]]
        r["summary"] = summary(r["verdict"], r["flags"], r["event_name"], r["name"],
                               (r.get("match") or {}).get("same_design_as"))
