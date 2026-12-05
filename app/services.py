"""Glue between the web layer, the database and the detection engine:
registering samples, (re)building fingerprints and running verification batches
in the background."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import db
from .config import settings
from .engine.ingest import UnsupportedFile, load
from .engine.pipeline import Engine, mark_duplicates
from .engine.util import name_from_filename

log = logging.getLogger("certiguard")

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
engine = Engine(settings.path("fingerprints"), settings.secret_key, settings)
pool = ThreadPoolExecutor(max_workers=max(1, settings.workers))


def safe_name(name: str) -> str:
    name = Path(name or "upload").name
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:120] or "upload"


def check_upload(filename: str, data: bytes) -> None:
    if Path(filename).suffix.lower() not in ALLOWED:
        raise ValueError(f"{filename}: only PDF and image files are accepted")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError(f"{filename}: larger than {settings.max_upload_mb} MB")


# ---------------------------------------------------------------- events
def load_all_events() -> int:
    n = 0
    for ev in db.all_("SELECT id, name FROM events WHERE status='ready'"):
        n += engine.load(ev["id"], ev["name"])
    return n


def manifest_hash(event: dict, samples: list[dict]) -> str:
    body = json.dumps({"event": event["id"], "name": event["name"], "club": event["club"],
                       "samples": sorted(s["sha256"] for s in samples)}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def rebuild_fingerprint(event_id: int) -> dict:
    ev = db.one("SELECT * FROM events WHERE id=?", event_id)
    samples = db.all_("SELECT * FROM samples WHERE event_id=? ORDER BY id", event_id)
    if not samples:
        engine.forget(event_id)
        db.run("UPDATE events SET status='draft', manifest_sha256=NULL, summary=NULL WHERE id=?", event_id)
        return {}
    docs, names = [], []
    for s in samples:
        docs.append(load(Path(s["path"]).read_bytes(), s["filename"]))
        names.append(s["recipient_name"])
    fp = engine.build(event_id, ev["name"], docs, names,
                      {"event": ev["name"], "club": ev["club"], "date": ev["event_date"]})
    d = fp.data
    summary = {
        "samples": len(samples),
        "reference_sample": d["reference_sample"],
        "fixed_area_percent": round(100 * d["fixed_area"], 1),
        "name_fields": len(d["regions"]),
        "expected_words": len(d["static_tokens"]),
        "made_with": d["meta_profile"].get("tools", []),
        "fonts": d["meta_profile"].get("font_bases", [])[:8],
        "page_sizes": d["meta_profile"].get("page_sizes", []),
        "name_fonts": list((d["name_style"].get("pdf") or {}).get("fonts", {}).keys()),
        "title_holds_recipient_name": d["meta_profile"].get("title_holds_name", False),
    }
    db.run("UPDATE events SET status='ready', manifest_sha256=?, summary=? WHERE id=?",
           manifest_hash(ev, samples), json.dumps(summary), event_id)
    return summary


def add_samples(event_id: int, files: list[tuple[str, bytes]], recipients: list[str | None],
                user: dict) -> list[str]:
    folder = settings.path("samples", str(event_id))
    errors = []
    for i, (name, data) in enumerate(files):
        name = safe_name(name)
        try:
            check_upload(name, data)
            load(data, name)  # validate it can be read
        except (ValueError, UnsupportedFile) as exc:
            errors.append(str(exc))
            continue
        sha = hashlib.sha256(data).hexdigest()
        if db.one("SELECT id FROM samples WHERE event_id=? AND sha256=?", event_id, sha):
            errors.append(f"{name}: already uploaded")
            continue
        path = folder / f"{sha[:16]}{Path(name).suffix.lower()}"
        path.write_bytes(data)
        rec = recipients[i] if i < len(recipients) and recipients[i] else name_from_filename(name)
        db.run("INSERT INTO samples(event_id,filename,sha256,path,recipient_name,uploaded_by,created_at) "
               "VALUES (?,?,?,?,?,?,?)", event_id, name, sha, str(path), rec, user["id"], db.now())
    return errors


def integrity(event_id: int) -> dict:
    ev = db.one("SELECT * FROM events WHERE id=?", event_id)
    samples = db.all_("SELECT * FROM samples WHERE event_id=? ORDER BY id", event_id)
    out, ok = [], True
    for s in samples:
        p = Path(s["path"])
        actual = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
        good = actual == s["sha256"]
        ok &= good
        out.append({"filename": s["filename"], "recorded_sha256": s["sha256"], "actual_sha256": actual,
                    "ok": good})
    recomputed = manifest_hash(ev, samples) if samples else None
    ok &= recomputed == ev["manifest_sha256"]
    return {"event_id": event_id, "ok": ok, "manifest_sha256": ev["manifest_sha256"],
            "recomputed_sha256": recomputed, "samples": out}


# ---------------------------------------------------------------- batches
def parse_roster(data: bytes | None) -> dict[str, dict]:
    """CSV with a file column and a student name column (USN optional). Header names
    are matched loosely: file/filename, name/student/student_name, usn/roll."""
    if not data:
        return {}
    text = data.decode("utf-8-sig", "ignore")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {}
    head = [h.strip().lower() for h in rows[0]]

    def col(*keys):
        for i, h in enumerate(head):
            if any(k in h for k in keys):
                return i
        return None
    fi, ni, ui = col("file"), col("name", "student"), col("usn", "roll", "seat")
    if fi is None or ni is None:
        return {}
    out = {}
    for r in rows[1:]:
        if len(r) <= max(fi, ni):
            continue
        key = Path(r[fi].strip()).name.lower()
        out[key] = {"name": r[ni].strip(), "usn": r[ui].strip() if ui is not None and ui < len(r) else ""}
    return out


def start_batch(label: str | None, files: list[tuple[str, bytes]], roster: dict, user: dict) -> int:
    bid = db.run("INSERT INTO batches(label,created_by,created_at,status,total,done) VALUES (?,?,?,?,?,0)",
                 label, user["id"], db.now(), "queued", len(files))
    folder = settings.path("uploads", str(bid))
    jobs = []
    for i, (name, data) in enumerate(files):
        name = safe_name(name)
        path = folder / f"{i:03d}_{name}"
        path.write_bytes(data)
        r = roster.get(name.lower()) or roster.get(Path(name).stem.lower() + Path(name).suffix.lower())
        if r and r.get("name"):
            student, usn, source = r["name"], r.get("usn") or None, "roster"
        else:
            student, usn, source = (name_from_filename(name) or None), None, "filename"
        jobs.append((i, name, path, student, usn, source))
    pool.submit(_run_batch, bid, jobs)
    return bid


def _run_one(bid: int, job) -> dict:
    i, name, path, student, usn, source = job
    data = path.read_bytes()
    try:
        check_upload(name, data)
        doc = load(data, name)
        result, png, png_blur = engine.verify(doc, student, usn, source)
        ev_dir = settings.path("evidence", str(bid))
        (ev_dir / f"{i:03d}.png").write_bytes(png)
        (ev_dir / f"{i:03d}_private.png").write_bytes(png_blur)
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
        log.warning("batch %s file %s failed: %s", bid, name, exc)
        log.debug(traceback.format_exc())
        result = {"filename": name, "sha256": hashlib.sha256(data).hexdigest(), "error": str(exc),
                  "verdict": "error", "risk": 0, "summary": f"Could not read this file: {exc}",
                  "student_name": student, "student_usn": usn, "event_id": None, "event_name": None,
                  "flags": []}
    rid = db.run("INSERT INTO results(batch_id,position,filename,sha256,student_name,student_usn,event_id,"
                 "event_name,verdict,risk,summary,data,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 bid, i, name, result["sha256"], student, usn, result.get("event_id"),
                 result.get("event_name"), result["verdict"], result["risk"], result["summary"],
                 json.dumps(result, default=str), db.now())
    db.run("UPDATE batches SET done=done+1 WHERE id=?", bid)
    result["_rid"] = rid
    return result


def _run_batch(bid: int, jobs) -> None:
    db.run("UPDATE batches SET status='running' WHERE id=?", bid)
    results = []
    with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as inner:
        for r in inner.map(lambda j: _run_one(bid, j), jobs):
            results.append(r)
    mark_duplicates(results)
    for r in results:
        if r.get("error"):
            continue
        db.run("UPDATE results SET verdict=?, risk=?, summary=?, data=? WHERE id=?", r["verdict"], r["risk"],
               r["summary"], json.dumps({k: v for k, v in r.items() if k != "_rid"}, default=str), r["_rid"])
    db.run("UPDATE batches SET status='done', finished_at=? WHERE id=?", db.now(), bid)
