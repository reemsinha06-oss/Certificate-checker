"""Request/response models. These drive the interactive documentation at /docs."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["admin", "club_head", "teacher", "hod", "proctor"]
Verdict = Literal["consistent", "review", "high_risk", "unregistered"]


class User(BaseModel):
    id: int
    username: str
    role: Role
    display_name: str | None = None
    club: str | None = None
    created_at: str | None = None
    demo: bool = Field(False, description="Listed under 'Demo accounts' on the login page.")


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: User


class LoginIn(BaseModel):
    username: str = Field(examples=["teacher"])
    password: str = Field(examples=["teacher123"])


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=40, examples=["acm.head"])
    password: str = Field(min_length=6, examples=["change-me-please"])
    role: Role = Field(examples=["club_head"])
    display_name: str | None = Field(None, examples=["ACM chairperson"])
    club: str | None = Field(None, description="Required for club heads: the club whose events they manage.",
                             examples=["BMSCE ACM Student Chapter"])
    demo: bool = Field(False, description="List this account and its password on the login page "
                                          "(only while DEMO_USERS=true). For hackathon demos only.")


class EventIn(BaseModel):
    name: str = Field(min_length=2, examples=["ACM Orientation 2026-27"])
    club: str | None = Field(None, description="Defaults to the club head's own club.",
                             examples=["BMSCE ACM Student Chapter"])
    event_date: str | None = Field(None, examples=["2026-09-24"])
    description: str | None = Field(None, examples=["Orientation for first-year members"])


class Sample(BaseModel):
    id: int
    filename: str
    sha256: str
    recipient_name: str | None = None
    created_at: str


class Event(BaseModel):
    id: int
    name: str
    club: str
    event_date: str | None = None
    description: str | None = None
    status: Literal["draft", "ready"]
    created_at: str
    manifest_sha256: str | None = Field(None, description="SHA-256 over all genuine samples (hash lock).")
    summary: dict | None = Field(None, description="What the fingerprint learned, in brief.")
    samples: list[Sample] = []
    detected: dict | None = Field(None, description="What was read off the certificate when the event was "
                                                    "registered from one (name, date, organiser).")
    locked: bool = Field(False, description="Demo data: read-only for everyone except the admin.")
    warnings: list[str] = []


class EventPatch(BaseModel):
    name: str | None = Field(None, min_length=2, examples=["KernelX - Sensors Week 2026"])
    event_date: str | None = Field(None, examples=["2026-11-04"])
    description: str | None = None


class RegisteredFile(BaseModel):
    file: str
    event_id: int | None
    event_name: str | None
    action: Literal["created", "added", "already", "skipped"] = Field(
        description="created = a new event was registered from it; added = extra sample for an existing "
                    "event; already = that exact file is already a sample; skipped = another club's event.")
    how: str
    recipient: str | None = None
    detected: dict | None = None


class Registration(BaseModel):
    events: list[Event]
    files: list[RegisteredFile]
    warnings: list[str] = []


class Flag(BaseModel):
    code: str = Field(examples=["META_TITLE_OTHER_PERSON"])
    severity: Literal["info", "low", "medium", "high"]
    weight: int = Field(description="Contribution to the risk score (0-95).")
    title: str
    detail: str
    category: str = Field(examples=["metadata", "visual", "text", "name", "identity", "qr"])
    boxes: list[list[float]] = Field([], description="Normalised [x0,y0,x1,y1] areas on the evidence image.")


class ResultBrief(BaseModel):
    id: int
    position: int
    filename: str
    student_name: str | None
    student_usn: str | None
    event_id: int | None
    event_name: str | None
    verdict: Verdict | Literal["error"]
    risk: int
    summary: str
    evidence_url: str | None = None
    locked: bool = False


class Batch(BaseModel):
    id: int
    label: str | None
    status: Literal["queued", "running", "done"]
    total: int
    done: int
    created_at: str
    finished_at: str | None = None
    counts: dict[str, int] = {}
    results: list[ResultBrief] = []
    locked: bool = Field(False, description="Demo data: read-only for everyone except the admin.")
    warnings: list[str] = []


class BatchPatch(BaseModel):
    label: str | None = Field(None, examples=["CSE-DS 1st sem, activity points"])


class Integrity(BaseModel):
    event_id: int
    ok: bool
    manifest_sha256: str | None
    recomputed_sha256: str | None
    samples: list[dict]
