import csv
import io
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from .. import db, services
from ..config import settings
from ..schemas import Batch
from ..security import VERIFIERS, require

router = APIRouter(prefix="/api/verify", tags=["3. Check certificates (teachers, HODs, proctors)"])
verifier = require(*VERIFIERS)


def _batch(batch_id: int, user: dict) -> dict:
    b = db.one("SELECT * FROM batches WHERE id=?", batch_id)
    if not b:
        raise HTTPException(404, "No such batch")
    if user["role"] not in ("admin", "hod") and b["created_by"] != user["id"]:
        raise HTTPException(403, "This batch belongs to someone else")
    return b


def _brief(r: dict) -> dict:
    return {"id": r["id"], "position": r["position"], "filename": r["filename"],
            "student_name": r["student_name"], "student_usn": r["student_usn"], "event_id": r["event_id"],
            "event_name": r["event_name"], "verdict": r["verdict"], "risk": r["risk"], "summary": r["summary"],
            "evidence_url": f"/api/verify/results/{r['id']}/evidence.png" if r["verdict"] != "error" else None}


def _batch_out(b: dict) -> dict:
    rows = db.all_("SELECT * FROM results WHERE batch_id=? ORDER BY risk DESC, position", b["id"])
    counts = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {**{k: b[k] for k in ("id", "label", "status", "total", "done", "created_at", "finished_at")},
            "counts": counts, "results": [_brief(r) for r in rows]}


@router.post("/batch", response_model=Batch, status_code=202, summary="Check a whole class's certificates")
async def start_batch(files: list[UploadFile] = File(..., description="All certificates handed in (PDF/JPG/PNG)."),
                      roster: UploadFile | None = File(None, description="Optional CSV: file, student_name, usn"),
                      label: str | None = Form(None, examples=["CSE-DS 1st sem, activity points"]),
                      user: dict = Depends(verifier)):
    """Upload everything a class handed in, in one go. Certificates from different
    events can be mixed: each one is matched to its event automatically.

    Processing runs in the background; poll `GET /api/verify/batches/{id}` for
    progress and results (most suspicious first).

    **Roster (optional):** a CSV with columns `file`, `student_name`, `usn` tells the
    app who handed in which file, so it can catch certificates made out to someone
    else. Without it the student's name is guessed from the file name."""
    if not files:
        raise HTTPException(422, "Upload at least one file")
    payload = [(f.filename or f"file{i}", await f.read()) for i, f in enumerate(files)]
    roster_map = services.parse_roster(await roster.read() if roster else None)
    bid = services.start_batch(label, payload, roster_map, user)
    db.audit(user["username"], "start_batch", {"batch": bid, "files": len(payload)})
    return _batch_out(db.one("SELECT * FROM batches WHERE id=?", bid))


@router.get("/batches", response_model=list[Batch], summary="My batches")
def list_batches(user: dict = Depends(verifier)):
    if user["role"] in ("admin", "hod"):
        rows = db.all_("SELECT * FROM batches ORDER BY id DESC LIMIT 50")
    else:
        rows = db.all_("SELECT * FROM batches WHERE created_by=? ORDER BY id DESC LIMIT 50", user["id"])
    out = []
    for b in rows:
        o = _batch_out(b)
        o["results"] = []
        out.append(o)
    return out


@router.get("/batches/{batch_id}", response_model=Batch, summary="Progress and results of one batch")
def get_batch(batch_id: int, user: dict = Depends(verifier)):
    return _batch_out(_batch(batch_id, user))


@router.get("/batches/{batch_id}/report.csv", summary="Download the batch as a spreadsheet (CSV)")
def report(batch_id: int, user: dict = Depends(verifier)):
    _batch(batch_id, user)
    rows = db.all_("SELECT * FROM results WHERE batch_id=? ORDER BY risk DESC, position", batch_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["file", "student", "usn", "event", "verdict", "risk", "summary", "name_on_certificate",
                "usn_on_certificate", "findings"])
    for r in rows:
        d = json.loads(r["data"] or "{}")
        findings = " | ".join(f"{f['title']}: {f['detail']}" for f in d.get("flags", []) if f.get("weight", 0) > 0)
        w.writerow([r["filename"], r["student_name"], r["student_usn"], r["event_name"], r["verdict"], r["risk"],
                    r["summary"], d.get("name"), d.get("usn"), findings])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="certiguard_batch_{batch_id}.csv"'})


@router.get("/results/{result_id}", summary="Full findings for one certificate")
def result(result_id: int, user: dict = Depends(verifier)):
    """Everything the checks produced: verdict, risk, each finding with its weight and
    explanation, the name/USN read off the certificate, which event it matched (and
    how confidently), alignment quality, metadata and wording checks."""
    r = db.one("SELECT * FROM results WHERE id=?", result_id)
    if not r:
        raise HTTPException(404, "No such result")
    _batch(r["batch_id"], user)
    d = json.loads(r["data"] or "{}")
    d.update({"id": r["id"], "batch_id": r["batch_id"],
              "evidence_url": f"/api/verify/results/{r['id']}/evidence.png"})
    return d


@router.get("/results/{result_id}/evidence.png", summary="Evidence image (genuine vs submitted, findings boxed)",
            response_class=FileResponse)
def evidence(result_id: int, private: bool = Query(False, description="Blur names (for projecting)"),
             user: dict = Depends(verifier)):
    r = db.one("SELECT * FROM results WHERE id=?", result_id)
    if not r:
        raise HTTPException(404, "No such result")
    _batch(r["batch_id"], user)
    p = settings.path("evidence", str(r["batch_id"])) / f"{r['position']:03d}{'_private' if private else ''}.png"
    if not p.exists():
        raise HTTPException(404, "No evidence image for this file")
    return FileResponse(p, media_type="image/png")
