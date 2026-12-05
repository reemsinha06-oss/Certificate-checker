import csv
import io
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .. import db, services
from ..schemas import Batch, BatchPatch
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


def _editable(b: dict, user: dict) -> dict:
    if services.read_only(user, b):
        raise HTTPException(403, services.LOCKED_MSG)
    return b


def _brief(r: dict) -> dict:
    return {"id": r["id"], "position": r["position"], "filename": r["filename"], "locked": bool(r.get("locked")),
            "student_name": r["student_name"], "student_usn": r["student_usn"], "event_id": r["event_id"],
            "event_name": r["event_name"], "verdict": r["verdict"], "risk": r["risk"], "summary": r["summary"],
            "evidence_url": f"/api/verify/results/{r['id']}/evidence.png" if r["verdict"] != "error" else None}


def _batch_out(b: dict) -> dict:
    rows = db.all_("SELECT * FROM results WHERE batch_id=? ORDER BY risk DESC, position", b["id"])
    counts = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {**{k: b[k] for k in ("id", "label", "status", "total", "done", "created_at", "finished_at")},
            "locked": bool(b.get("locked")),
            "counts": counts, "results": [_brief(r) for r in rows]}


async def _read(files: list[UploadFile], roster: UploadFile | None):
    payload = [(f.filename or f"file{i}", await f.read()) for i, f in enumerate(files or [])]
    files_out, warnings = await run_in_threadpool(services.expand_uploads, payload)
    if not files_out:
        raise HTTPException(422, "No certificates found in the upload (PDF, JPG or PNG, or a .zip of them). "
                            + " ".join(warnings))
    return files_out, services.parse_roster(await roster.read() if roster else None), warnings


FILES_HELP = ("All certificates handed in (PDF/JPG/PNG) - as many as you like in one go, "
              "or a .zip of them (e.g. Google Classroom's 'Download all').")
ROSTER_HELP = "Optional CSV: file, student_name, usn"


@router.post("/batch", response_model=Batch, status_code=202, summary="Check a whole class's certificates")
async def start_batch(files: list[UploadFile] = File(..., description=FILES_HELP),
                      roster: UploadFile | None = File(None, description=ROSTER_HELP),
                      label: str | None = Form(None, examples=["CSE-DS 1st sem, activity points"]),
                      user: dict = Depends(verifier)):
    """Upload everything a class handed in, in one go (75+ files is fine, or one .zip).
    Certificates from different events can be mixed: each one is matched to its event
    automatically.

    Processing runs in the background; poll `GET /api/verify/batches/{id}` for
    progress and results (most suspicious first).

    **Roster (optional):** a CSV with columns `file`, `student_name`, `usn` tells the
    app who handed in which file, so it can catch certificates made out to someone
    else. Without it the student's name is guessed from the file name (or from the
    folder name, for a zip with one folder per student)."""
    payload, roster_map, warnings = await _read(files, roster)
    bid = services.start_batch(label, payload, roster_map, user)
    db.audit(user["username"], "start_batch", {"batch": bid, "files": len(payload)})
    return {**_batch_out(db.one("SELECT * FROM batches WHERE id=?", bid)), "warnings": warnings}


@router.post("/batches/{batch_id}/files", response_model=Batch, status_code=202,
             summary="Add more certificates to a batch")
async def add_files(batch_id: int, files: list[UploadFile] = File(..., description=FILES_HELP),
                    roster: UploadFile | None = File(None, description=ROSTER_HELP),
                    user: dict = Depends(verifier)):
    """Late submissions: the new files are checked in the background and the whole
    batch is re-checked for duplicates once they are done."""
    _editable(_batch(batch_id, user), user)
    payload, roster_map, warnings = await _read(files, roster)
    services.add_to_batch(batch_id, payload, roster_map)
    db.audit(user["username"], "add_to_batch", {"batch": batch_id, "files": len(payload)})
    return {**_batch_out(db.one("SELECT * FROM batches WHERE id=?", batch_id)), "warnings": warnings}


@router.patch("/batches/{batch_id}", response_model=Batch, summary="Rename a batch")
def rename_batch(batch_id: int, body: BatchPatch, user: dict = Depends(verifier)):
    _editable(_batch(batch_id, user), user)
    db.run("UPDATE batches SET label=? WHERE id=?", (body.label or "").strip() or None, batch_id)
    return _batch_out(db.one("SELECT * FROM batches WHERE id=?", batch_id))


@router.delete("/batches/{batch_id}", status_code=204, response_class=Response,
               summary="Delete a batch and everything in it")
def delete_batch(batch_id: int, user: dict = Depends(verifier)):
    """Removes the batch, its results, the uploaded files and the evidence images."""
    _editable(_batch(batch_id, user), user)
    services.delete_batch(batch_id)
    db.audit(user["username"], "delete_batch", {"batch": batch_id})
    return Response(status_code=204)


@router.delete("/results/{result_id}", response_model=Batch, summary="Remove one certificate from its batch")
def delete_result(result_id: int, user: dict = Depends(verifier)):
    """Takes the file out of the batch (e.g. uploaded by mistake) and re-checks the
    rest for duplicates. Returns the updated batch."""
    r = db.one("SELECT * FROM results WHERE id=?", result_id)
    if not r:
        raise HTTPException(404, "No such result")
    _editable(_batch(r["batch_id"], user), user)
    _editable(r, user)
    bid = services.delete_result(result_id)
    db.audit(user["username"], "delete_result", {"batch": bid, "file": r["filename"]})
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
    p = services.evidence_file(r["batch_id"], r["position"], private)
    if not p.exists():
        raise HTTPException(404, "No evidence image for this file")
    return FileResponse(p, media_type="image/png")
