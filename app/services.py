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
import shutil
import threading
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from . import db
from .config import settings
from .engine import evidence, eventinfo, match
from .engine.ingest import UnsupportedFile, load
from .engine.pipeline import Engine, mark_duplicates
from .engine.util import name_from_filename, tokens

log = logging.getLogger("certiguard")

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
MAX_FILES_PER_UPLOAD = 1000
MAX_ZIP_TOTAL = 1024 * 1024 * 1024    # 1 GB uncompressed per zip, against zip bombs
_batch_lock = threading.Lock()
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


def expand_uploads(files: list[tuple[str, bytes]]) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Unpack .zip uploads (e.g. Google Classroom's 'Download all') into their certificates.
    A file inside a folder is named '<folder>_<file>', so a per-student folder name
    ('Asha Rao/certificate.pdf') still tells the app who handed it in."""
    out, warnings = [], []
    limit = settings.max_upload_mb * 1024 * 1024
    for name, data in files:
        if not (name.lower().endswith(".zip") or data[:4] == b"PK\x03\x04"):
            out.append((name, data))
            continue
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            warnings.append(f"{name}: not a valid zip file")
            continue
        total = 0
        for info in zf.infolist():
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            if info.is_dir() or not parts or parts[0] == "__MACOSX" or parts[-1].startswith("."):
                continue
            if Path(parts[-1]).suffix.lower() not in ALLOWED:
                continue
            with zf.open(info) as fh:
                blob = fh.read(limit + 1)
            if len(blob) > limit:
                warnings.append(f"{name}/{parts[-1]}: larger than {settings.max_upload_mb} MB")
                continue
            total += len(blob)
            if total > MAX_ZIP_TOTAL:
                warnings.append(f"{name}: more than 1 GB unpacked; the rest was skipped")
                break
            out.append((f"{parts[-2]}_{parts[-1]}" if len(parts) >= 2 else parts[-1], blob))
    if len(out) > MAX_FILES_PER_UPLOAD:
        warnings.append(f"Only the first {MAX_FILES_PER_UPLOAD} files were taken")
        out = out[:MAX_FILES_PER_UPLOAD]
    return out, warnings


LOCKED_MSG = ("This is part of the demo data, so it is read-only (only the admin can change it). "
              "Make your own to try this: register a new event or start a new batch.")


def read_only(user: dict, row: dict | None) -> bool:
    """Demo data that was locked (scripts/go_live.sh) stays as it is for everyone but the admin."""
    return bool(row and row.get("locked")) and user["role"] != "admin"


def lock_demo_data() -> dict:
    """Make everything that exists now read-only for non-admins, so visitors of the
    public site cannot delete the demo for the next person."""
    out = {}
    with db.tx() as c:
        for table in ("events", "batches", "results"):
            out[table] = c.execute(f"UPDATE {table} SET locked=1 WHERE locked IS NULL OR locked=0").rowcount
    return out


def unlock_demo_data() -> None:
    for table in ("events", "batches", "results"):
        db.run(f"UPDATE {table} SET locked=0")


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
            doc = load(data, name)  # also validates that it can be read
        except (ValueError, UnsupportedFile) as exc:
            errors.append(str(exc))
            continue
        sha = hashlib.sha256(data).hexdigest()
        if db.one("SELECT id FROM samples WHERE event_id=? AND sha256=?", event_id, sha):
            errors.append(f"{name}: already uploaded")
            continue
        path = folder / f"{sha[:16]}{Path(name).suffix.lower()}"
        path.write_bytes(data)
        rec = recipients[i] if i < len(recipients) and recipients[i] else _recipient(name, doc)
        db.run("INSERT INTO samples(event_id,filename,sha256,path,recipient_name,uploaded_by,created_at) "
               "VALUES (?,?,?,?,?,?,?)", event_id, name, sha, str(path), rec, user["id"], db.now())
    return errors


def _recipient(filename: str, doc) -> str | None:
    """Whose certificate a sample is: from the file name if it holds a name, else read off it."""
    from_file = name_from_filename(filename)
    if len(from_file.split()) >= 2:
        return from_file
    read = eventinfo.find_recipient(doc.text)
    return read if read and len(read.split()) >= 2 else (from_file or None)


def _key(name: str) -> set[str]:
    return {t for t in tokens(name or "") if t not in {"the", "of", "and", "event", "session", "certificate"}}


def same_event_name(a: str | None, b: str | None) -> bool:
    """'KernelX' ~ 'KernelX - Sensors Week 2026', 'TECH QUEST' ~ 'Tech Quest'; 'Tech Quest' !~ 'Brain Breaker'."""
    ka, kb = _key(a), _key(b)
    if not ka or not kb:
        return False
    return ka <= kb or kb <= ka or len(ka & kb) / len(ka | kb) >= 0.5


def _dates_clash(a: str | None, b: str | None) -> bool:
    from datetime import date
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days) > 7
    except (TypeError, ValueError):
        return False


def can_manage(user: dict, ev: dict) -> bool:
    return user["role"] == "admin" or (
        user["role"] == "club_head" and (user["club"] or "").strip().lower() == ev["club"].strip().lower())


def register_from_certificates(files: list[tuple[str, bytes]], user: dict, club: str) -> dict:
    """Register events from genuine certificates alone: no event name to type in.

    Each certificate is first compared with the events already registered (same design
    and wording = same event, so it becomes an extra sample there). Otherwise the event
    name and date are read off the certificate itself, certificates with the same event
    name are grouped, and each group becomes a new event whose fingerprint is learned
    straight away."""
    files, warnings = expand_uploads(files)
    with engine._lock:
        fps = dict(engine._fps)
    groups: list[dict] = []     # {event, info, files: [(name, data, recipient)]}
    report = []
    for name, data in files:
        name = safe_name(name)
        try:
            check_upload(name, data)
            doc = load(data, name)
        except (ValueError, UnsupportedFile) as exc:
            warnings.append(str(exc))
            continue
        if not eventinfo.looks_like_certificate(doc.text):
            warnings.append(f"{name}: this does not look like a certificate (none of the usual wording, such as "
                            "'certificate', 'awarded' or 'participation'), so no event was registered from it")
            continue
        info = eventinfo.extract(doc, name_from_filename(name), settings)
        info["file"] = name
        rec = _recipient(name, doc)
        target, how = None, None
        m = match.identify(doc, fps) if fps else {"event_id": None}
        if m["event_id"] is not None:
            ev = db.one("SELECT * FROM events WHERE id=?", m["event_id"])
            named_other = (info["name"] and info["confidence"] >= 0.7 and ev
                           and (not same_event_name(info["name"], ev["name"])
                                or _dates_clash(info["date"], ev["event_date"])))
            if ev and not named_other:
                target, how = ev, "same design and wording as this registered event"
        if target is None and info["name"]:
            for ev in db.all_("SELECT * FROM events WHERE lower(club)=lower(?)", club):
                if same_event_name(info["name"], ev["name"]) and not _dates_clash(info["date"], ev["event_date"]):
                    target, how = ev, "an event with this name is already registered"
                    break
        sha = hashlib.sha256(data).hexdigest()
        if target is not None and read_only(user, target) and can_manage(user, target):
            report.append({"file": name, "event_id": target["id"], "event_name": target["name"],
                           "action": "already", "how": "this event is already registered (demo data, so it "
                           "was left unchanged)", "detected": info})
            continue
        if target is not None and db.one("SELECT id FROM samples WHERE event_id=? AND sha256=?", target["id"], sha):
            report.append({"file": name, "event_id": target["id"], "event_name": target["name"],
                           "action": "already", "how": "this exact file is already one of its samples",
                           "detected": info})
            continue
        if target is not None and not can_manage(user, target):
            warnings.append(f"{name}: this is a certificate of '{target['name']}' ({target['club']}), "
                            "which only that club can change")
            report.append({"file": name, "event_id": target["id"], "event_name": target["name"],
                           "action": "skipped", "how": "belongs to another club", "detected": info})
            continue
        group = None
        if target is not None:
            group = next((g for g in groups if g["event"] and g["event"]["id"] == target["id"]), None)
            if group is None:
                group = {"event": target, "info": info, "files": [], "how": how}
                groups.append(group)
        else:
            for g in groups:
                if g["event"] is None and same_event_name(info["name"], g["info"]["name"]) \
                        and not _dates_clash(info["date"], g["info"]["date"]):
                    group = g
                    break
            if group is None:
                group = {"event": None, "info": info, "files": [], "how": "event name read from the certificate"}
                groups.append(group)
        group["files"].append((name, data, rec))

    touched = []
    for g in groups:
        ev, info = g["event"], g["info"]
        created = ev is None
        if created:
            title = info["name"] or f"Untitled event ({Path(g['files'][0][0]).stem})"
            if not info["name"]:
                warnings.append(f"{g['files'][0][0]}: could not read the event name; it was registered as "
                                f"'{title}', please rename it")
            eid = db.run("INSERT INTO events(name,club,event_date,description,created_by,created_at,status,detected) "
                         "VALUES (?,?,?,?,?,?, 'draft', ?)", title[:120], club.strip(), info["date"],
                         info.get("organiser") and f"Organised by {info['organiser']}", user["id"], db.now(),
                         json.dumps(info))
            ev = db.one("SELECT * FROM events WHERE id=?", eid)
            db.audit(user["username"], "create_event", {"id": eid, "name": title, "from": "certificate"})
        errs = add_samples(ev["id"], [(n, d) for n, d, _ in g["files"]], [r for _, _, r in g["files"]], user)
        warnings += errs
        try:
            rebuild_fingerprint(ev["id"])
        except Exception as exc:  # noqa: BLE001
            log.warning("fingerprint for event %s failed: %s", ev["id"], exc)
            warnings.append(f"'{ev['name']}': could not learn from these samples ({exc})")
        touched.append(ev["id"])
        for n, _, r in g["files"]:
            report.append({"file": n, "event_id": ev["id"], "event_name": ev["name"],
                           "action": "created" if created else "added", "how": g["how"], "recipient": r,
                           "detected": info})
    db.audit(user["username"], "register_from_certificates", {"files": len(files), "events": touched})
    return {"events": touched, "files": report, "warnings": warnings}


def rename_event(event_id: int, name: str | None, event_date: str | None, description: str | None) -> None:
    ev = db.one("SELECT * FROM events WHERE id=?", event_id)
    name = (name or ev["name"]).strip()[:120]
    db.run("UPDATE events SET name=?, event_date=?, description=? WHERE id=?", name,
           event_date if event_date is not None else ev["event_date"],
           description if description is not None else ev["description"], event_id)
    if name != ev["name"]:
        db.run("UPDATE results SET event_name=? WHERE event_id=?", name, event_id)
        samples = db.all_("SELECT * FROM samples WHERE event_id=?", event_id)
        if samples:  # the hash lock covers the name, so re-seal it
            db.run("UPDATE events SET manifest_sha256=? WHERE id=?",
                   manifest_hash(db.one("SELECT * FROM events WHERE id=?", event_id), samples), event_id)
        engine.rename(event_id, name)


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


def create_batch(label: str | None, user: dict) -> int:
    return db.run("INSERT INTO batches(label,created_by,created_at,status,total,done,next_position) "
                  "VALUES (?,?,?,?,0,0,0)", label, user["id"], db.now(), "done")


def add_to_batch(bid: int, files: list[tuple[str, bytes]], roster: dict) -> int:
    """Queue more certificates for a batch (new or existing) and check them in the background."""
    if not files:
        return 0
    with _batch_lock:
        b = db.one("SELECT next_position FROM batches WHERE id=?", bid)
        last = db.one("SELECT MAX(position) AS m FROM results WHERE batch_id=?", bid)["m"]
        start = max(b["next_position"] or 0, -1 if last is None else last + 1)  # batches from before v1.1
        db.run("UPDATE batches SET next_position=?, total=total+?, status='running', finished_at=NULL WHERE id=?",
               start + len(files), len(files), bid)
    folder = settings.path("uploads", str(bid))
    jobs = []
    for i, (name, data) in enumerate(files):
        pos = start + i
        name = safe_name(name)
        path = folder / f"{pos:04d}_{name}"
        path.write_bytes(data)
        r = roster.get(name.lower()) or roster.get(Path(name).stem.lower() + Path(name).suffix.lower())
        if r and r.get("name"):
            student, usn, source = r["name"], r.get("usn") or None, "roster"
        else:
            student, usn, source = (name_from_filename(name) or None), None, "filename"
        jobs.append((pos, name, path, student, usn, source))
    pool.submit(_run_jobs, bid, jobs)
    return len(jobs)


def start_batch(label: str | None, files: list[tuple[str, bytes]], roster: dict, user: dict) -> int:
    bid = create_batch(label, user)
    add_to_batch(bid, files, roster)
    return bid


def _evidence_paths(bid: int, pos: int) -> list[Path]:
    d = settings.path("evidence", str(bid))
    return [d / f"{pos:04d}.png", d / f"{pos:04d}_private.png"]


def evidence_file(bid: int, pos: int, private: bool) -> Path:
    """Evidence image of one result (batches made before v1.1 used 3-digit file names)."""
    d = settings.path("evidence", str(bid))
    suffix = "_private" if private else ""
    new = d / f"{pos:04d}{suffix}.png"
    if new.exists() or pos > 999:
        return new
    old = d / f"{pos:03d}{suffix}.png"
    return _stronger_blur(d / f"{pos:03d}.png", old) if private and old.exists() else old


def _stronger_blur(normal: Path, private: Path) -> Path:
    """Privacy images made before v1.1 were only lightly blurred. Find the areas that
    were blurred (where they differ from the normal image) and wipe them out the new,
    stronger way. Cached next to the original."""
    out = private.with_name(private.stem + "_v2.png")
    if out.exists():
        return out
    try:
        a, b = cv2.imread(str(normal)), cv2.imread(str(private))
        if a is None or b is None or a.shape != b.shape:
            return private
        diff = (cv2.absdiff(a, b).max(axis=2) > 6).astype(np.uint8) * 255
        diff = cv2.dilate(diff, np.ones((15, 15), np.uint8))
        img = b.copy()
        H, W = img.shape[:2]
        n, _, stats, _ = cv2.connectedComponentsWithStats(diff)
        if any(w * h > 0.5 * H * W for _x, _y, w, h, _a in stats[1:n]):
            # the whole certificate was blurred (unknown layout): everything below the label
            img[evidence.BANNER_H:] = evidence.single_blur(b[evidence.BANNER_H:])
        else:
            for x, y, w, h, _area in stats[1:n]:
                if w > 10 and h > 10:
                    img[y:y + h, x:x + w] = evidence._obliterate(img[y:y + h, x:x + w])
        # keep the coloured outlines drawn around name fields and findings
        lines = np.zeros((H, W), bool)
        for colour in (evidence.AMBER, evidence.ORANGE, evidence.RED):
            lines |= np.all(a == np.array(colour, np.uint8), axis=2)
        img[lines] = a[lines]
        cv2.imwrite(str(out), img)
        return out
    except Exception as exc:  # noqa: BLE001 - fall back to the old image rather than failing
        log.warning("could not strengthen blur of %s: %s", private, exc)
        return private


def _run_one(bid: int, job) -> dict | None:
    pos, name, path, student, usn, source = job
    if not db.one("SELECT id FROM batches WHERE id=?", bid):
        return None  # batch was deleted while this file was waiting
    data = path.read_bytes()
    try:
        check_upload(name, data)
        doc = load(data, name)
        result, png, png_blur = engine.verify(doc, student, usn, source)
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
        log.warning("batch %s file %s failed: %s", bid, name, exc)
        log.debug(traceback.format_exc())
        png = png_blur = None
        result = {"filename": name, "sha256": hashlib.sha256(data).hexdigest(), "error": str(exc),
                  "verdict": "error", "risk": 0, "summary": f"Could not read this file: {exc}",
                  "student_name": student, "student_usn": usn, "event_id": None, "event_name": None,
                  "flags": []}
    if not db.one("SELECT id FROM batches WHERE id=?", bid):
        return None
    if png is not None:
        normal, private = _evidence_paths(bid, pos)
        normal.write_bytes(png)
        private.write_bytes(png_blur)
    rid = db.run("INSERT INTO results(batch_id,position,filename,sha256,student_name,student_usn,event_id,"
                 "event_name,verdict,risk,summary,data,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 bid, pos, name, result["sha256"], student, usn, result.get("event_id"),
                 result.get("event_name"), result["verdict"], result["risk"], result["summary"],
                 json.dumps(result, default=str), db.now())
    db.run("UPDATE batches SET done=done+1 WHERE id=?", bid)
    result["_rid"] = rid
    return result


def _run_jobs(bid: int, jobs) -> None:
    with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as inner:
        list(inner.map(lambda j: _run_one(bid, j), jobs))
    recheck_batch(bid)
    with _batch_lock:
        b = db.one("SELECT total, done FROM batches WHERE id=?", bid)
        if b and b["done"] >= b["total"]:
            db.run("UPDATE batches SET status='done', finished_at=? WHERE id=?", db.now(), bid)


def recheck_batch(bid: int) -> None:
    """Re-run the cross-file checks (same file handed in twice...) over the whole batch,
    e.g. after certificates were added or removed."""
    results = []
    for r in db.all_("SELECT id, data FROM results WHERE batch_id=?", bid):
        d = json.loads(r["data"] or "{}")
        if d.get("error"):
            continue
        d["flags"] = [f for f in d.get("flags", []) if f.get("code") not in ("DUPLICATE_FILE", "DUPLICATE_CERT")]
        d["_rid"] = r["id"]
        results.append(d)
    mark_duplicates(results)
    for d in results:
        rid = d.pop("_rid")
        db.run("UPDATE results SET verdict=?, risk=?, summary=?, data=? WHERE id=?", d["verdict"], d["risk"],
               d["summary"], json.dumps(d, default=str), rid)


def delete_result(rid: int) -> int:
    r = db.one("SELECT batch_id, position FROM results WHERE id=?", rid)
    bid = r["batch_id"]
    for private in (False, True):
        evidence_file(bid, r["position"], private).unlink(missing_ok=True)
    folder = settings.path("uploads", str(bid))
    for p in [*folder.glob(f"{r['position']:04d}_*"), *folder.glob(f"{r['position']:03d}_*")]:
        if p.name.split("_", 1)[0].lstrip("0") == str(r["position"]).lstrip("0"):
            p.unlink(missing_ok=True)
    db.run("DELETE FROM results WHERE id=?", rid)
    with _batch_lock:
        db.run("UPDATE batches SET total=MAX(total-1,0), done=MAX(done-1,0) WHERE id=?", bid)
    recheck_batch(bid)
    return bid


def delete_batch(bid: int) -> None:
    db.run("DELETE FROM results WHERE batch_id=?", bid)
    db.run("DELETE FROM batches WHERE id=?", bid)
    for sub in ("uploads", "evidence"):
        shutil.rmtree(settings.data_dir / sub / str(bid), ignore_errors=True)
