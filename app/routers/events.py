import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import db, services
from ..engine import qrcodes
from ..schemas import Event, EventIn, EventPatch, Integrity, Registration
from ..security import current_user, require

router = APIRouter(prefix="/api/events", tags=["2. Events & genuine samples (club heads)"])
club_or_admin = require("club_head", "admin")


def _event(event_id: int) -> dict:
    ev = db.one("SELECT * FROM events WHERE id=?", event_id)
    if not ev:
        raise HTTPException(404, "No such event")
    return ev


def _can_manage(user: dict, ev: dict) -> None:
    if not services.can_manage(user, ev):
        raise HTTPException(403, "Only this club's heads (or an admin) can change this event")
    if services.read_only(user, ev):
        raise HTTPException(403, services.LOCKED_MSG)


def _out(ev: dict) -> dict:
    ev = dict(ev)
    ev["summary"] = json.loads(ev["summary"]) if ev.get("summary") else None
    ev["detected"] = json.loads(ev["detected"]) if ev.get("detected") else None
    ev["samples"] = db.all_("SELECT id, filename, sha256, recipient_name, created_at FROM samples "
                            "WHERE event_id=? ORDER BY id", ev["id"])
    return ev


@router.get("", response_model=list[Event], summary="List registered events")
def list_events(user: dict = Depends(current_user)):
    rows = db.all_("SELECT * FROM events ORDER BY event_date DESC, id DESC")
    return [_out(e) for e in rows]


@router.post("/from-certificates", response_model=Registration, status_code=201,
             summary="Register events just by uploading genuine certificates")
async def register_from_certificates(
        files: list[UploadFile] = File(..., description="One or more genuine certificates (PDF/JPG/PNG, or a "
                                                        ".zip). Different events can be mixed."),
        club: str | None = Form(None, description="Admins only: which club these events belong to."),
        user: dict = Depends(club_or_admin)):
    """The easy way for club heads: **no event name to type**. Attach a genuine
    certificate and the app

    1. checks whether it belongs to an event that is already registered (same design and
       wording) - then it simply becomes one more genuine sample of that event;
    2. otherwise reads the **event name, date and organiser off the certificate**
       ('...for participating in TECH QUEST organized by...') and registers a new event
       for the club head's club;
    3. learns the fingerprint straight away.

    Certificates of several events can be uploaded together; they are grouped by
    event. A wrongly read name can be fixed afterwards with `PATCH /api/events/{id}`."""
    club_name = (club if user["role"] == "admin" and club else user["club"]) or ""
    if not club_name.strip():
        raise HTTPException(422, "Which club are these events for?")
    payload = [(f.filename or f"upload{i}", await f.read()) for i, f in enumerate(files)]
    out = await run_in_threadpool(services.register_from_certificates, payload, user, club_name)
    if not out["files"]:
        raise HTTPException(422, "Nothing could be registered. " + " ".join(out["warnings"]))
    return {"events": [_out(_event(eid)) for eid in out["events"]], "files": out["files"],
            "warnings": out["warnings"]}


@router.post("", response_model=Event, status_code=201, summary="Register an event by name")
def create_event(body: EventIn, user: dict = Depends(club_or_admin)):
    """Register an event by typing its name (the app's UI uses `/from-certificates`
    instead, which reads the name off a certificate). Club heads can only register
    events for their own club; the club is taken from their account."""
    club = body.club if user["role"] == "admin" and body.club else user["club"]
    if not club:
        raise HTTPException(422, "Which club is this event for?")
    eid = db.run("INSERT INTO events(name,club,event_date,description,created_by,created_at,status) "
                 "VALUES (?,?,?,?,?,?, 'draft')", body.name.strip(), club.strip(), body.event_date,
                 body.description, user["id"], db.now())
    db.audit(user["username"], "create_event", {"id": eid, "name": body.name})
    return _out(_event(eid))


@router.get("/{event_id}", response_model=Event, summary="One event, with its samples")
def get_event(event_id: int, user: dict = Depends(current_user)):
    return _out(_event(event_id))


@router.patch("/{event_id}", response_model=Event, summary="Rename an event or fix its date")
def update_event(event_id: int, body: EventPatch, user: dict = Depends(club_or_admin)):
    """For when the name read off the certificate is not quite right. The hash lock is
    re-sealed with the new name."""
    ev = _event(event_id)
    _can_manage(user, ev)
    services.rename_event(event_id, body.name, body.event_date, body.description)
    db.audit(user["username"], "update_event", {"id": event_id, "from": ev["name"], "to": body.name})
    return _out(_event(event_id))


@router.delete("/{event_id}", status_code=204, summary="Delete an event and its samples")
def delete_event(event_id: int, user: dict = Depends(club_or_admin)):
    ev = _event(event_id)
    _can_manage(user, ev)
    for s in db.all_("SELECT path FROM samples WHERE event_id=?", event_id):
        Path(s["path"]).unlink(missing_ok=True)
    db.run("DELETE FROM samples WHERE event_id=?", event_id)
    db.run("DELETE FROM events WHERE id=?", event_id)
    services.engine.forget(event_id)
    db.audit(user["username"], "delete_event", {"id": event_id})


@router.post("/{event_id}/samples", response_model=Event, summary="Upload genuine certificates and (re)learn the fingerprint")
async def upload_samples(event_id: int,
                         files: list[UploadFile] = File(..., description="Genuine certificates (PDF or images). "
                                                                         "Two or more different recipients work best."),
                         recipients: str | None = Form(None, description="Optional: recipient names in the same "
                                                                         "order, separated by commas or new lines."),
                         user: dict = Depends(club_or_admin)):
    """Upload a few **authentic** certificates for this event (ideally 2-4, for
    different recipients, including one of each type such as Participant/Winner).

    The app then learns the event's fingerprint: the fixed design, where the name
    goes and how it is lettered, the expected wording and the file's metadata
    profile. Every sample is SHA-256 hashed and the set is locked with a manifest
    hash so nobody can quietly swap a sample later."""
    ev = _event(event_id)
    _can_manage(user, ev)
    payload = [(f.filename or "upload", await f.read()) for f in files]
    payload, errors = await run_in_threadpool(services.expand_uploads, payload)
    names = [n.strip() or None for n in (recipients or "").replace("\n", ",").split(",")] if recipients else []
    errors += await run_in_threadpool(services.add_samples, event_id, payload, names, user)
    try:
        await run_in_threadpool(services.rebuild_fingerprint, event_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"Could not learn from these samples: {exc}") from exc
    db.audit(user["username"], "upload_samples", {"event": event_id, "files": len(payload), "errors": errors})
    out = _out(_event(event_id))
    out["warnings"] = errors
    return out


@router.delete("/{event_id}/samples/{sample_id}", response_model=Event, summary="Remove one sample")
def delete_sample(event_id: int, sample_id: int, user: dict = Depends(club_or_admin)):
    ev = _event(event_id)
    _can_manage(user, ev)
    s = db.one("SELECT * FROM samples WHERE id=? AND event_id=?", sample_id, event_id)
    if not s:
        raise HTTPException(404, "No such sample")
    Path(s["path"]).unlink(missing_ok=True)
    db.run("DELETE FROM samples WHERE id=?", sample_id)
    services.rebuild_fingerprint(event_id)
    db.audit(user["username"], "delete_sample", {"event": event_id, "sample": sample_id})
    return _out(_event(event_id))


@router.get("/{event_id}/fingerprint", summary="Everything the app learned (JSON)")
def fingerprint_json(event_id: int, user: dict = Depends(current_user)):
    """Full learned fingerprint: variable-field regions, lettering style, expected
    words and their positions, metadata profile, perceptual hash. Good to show judges
    that nothing is a black box."""
    _event(event_id)
    fp = services.engine.fingerprint(event_id)
    if not fp:
        raise HTTPException(404, "No genuine samples uploaded yet")
    return fp.data


@router.get("/{event_id}/preview.png", summary="Reference design with the learned name fields shaded",
            response_class=FileResponse)
def preview(event_id: int, private: bool = False, user: dict = Depends(current_user)):
    """`?private=1` blurs the names on the genuine sample (for projecting)."""
    _event(event_id)
    p = services.engine.folder(event_id) / "preview.png"
    fp = services.engine.fingerprint(event_id)
    if not p.exists() or fp is None:
        raise HTTPException(404, "No genuine samples uploaded yet")
    if not private:
        return FileResponse(p, media_type="image/png")
    import cv2
    from ..engine.evidence import _blur_regions
    img = _blur_regions(cv2.imread(str(p)), fp.regions)
    return Response(cv2.imencode(".png", img)[1].tobytes(), media_type="image/png")


@router.get("/{event_id}/qr.png", summary="Signed QR code to print on future certificates",
            response_class=Response)
def qr(event_id: int, user: dict = Depends(current_user)):
    """A QR code holding the event id and an HMAC signature. Certificates that carry it
    are recognised instantly; a made-up or edited QR is flagged as forged."""
    _event(event_id)
    return Response(qrcodes.png(qrcodes.payload(event_id, services.settings.secret_key)), media_type="image/png")


@router.get("/{event_id}/integrity", response_model=Integrity, summary="Prove the genuine samples were not swapped")
def check_integrity(event_id: int, user: dict = Depends(current_user)):
    """Re-hashes every stored sample and recomputes the manifest hash recorded when
    the fingerprint was built. `ok: false` means someone changed the reference set."""
    _event(event_id)
    return services.integrity(event_id)
