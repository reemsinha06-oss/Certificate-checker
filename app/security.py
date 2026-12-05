"""Passwords (PBKDF2-SHA256) and signed bearer tokens (HMAC-SHA256), using only the
standard library. Roles:

* ``admin``      - creates accounts, sees everything
* ``club_head``  - registers events for their own club and uploads genuine samples
* ``teacher`` / ``hod`` / ``proctor`` - upload students' certificates and read results
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

from . import db
from .config import settings

ROLES = ("admin", "club_head", "teacher", "hod", "proctor")
VERIFIERS = ("admin", "teacher", "hod", "proctor")
oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/token", auto_error=False)


def hash_password(password: str, iterations: int = 200_000) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, it, salt, digest = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(it)).hex()
        return hmac.compare_digest(calc, digest)
    except ValueError:
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def make_token(user: dict) -> str:
    payload = {"sub": user["id"], "role": user["role"], "exp": int(time.time()) + settings.token_hours * 3600}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(settings.secret_key, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(settings.secret_key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        payload = json.loads(_unb64(body))
        return payload if payload.get("exp", 0) > time.time() else None
    except Exception:  # noqa: BLE001
        return None


def public_user(u: dict) -> dict:
    return {k: u[k] for k in ("id", "username", "role", "display_name", "club", "created_at")}


def current_user(request: Request, token: str | None = Depends(oauth2)) -> dict:
    # images and CSV downloads opened straight from the browser can pass ?token=...
    token = token or request.query_params.get("token")
    payload = read_token(token) if token else None
    user = db.one("SELECT * FROM users WHERE id=?", payload["sub"]) if payload else None
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Log in first (Authorize button in /docs)",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def require(*roles: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                f"This needs one of these roles: {', '.join(roles)}")
        return user
    return dep


def ensure_admin_and_demo_users() -> None:
    if not db.one("SELECT id FROM users WHERE username=?", settings.admin_username):
        db.run("INSERT INTO users(username,password_hash,role,display_name,club,created_at) VALUES (?,?,?,?,?,?)",
               settings.admin_username, hash_password(settings.admin_password), "admin", "Administrator",
               None, db.now())
    if not settings.demo_users:
        return
    demo = [("teacher", "teacher123", "teacher", "Class teacher", None),
            ("hod", "hod123", "hod", "Head of Department", None),
            ("proctor", "proctor123", "proctor", "Proctor", None),
            ("clubhead", "club123", "club_head", "Demo club head", "BMSCE ACM Student Chapter")]
    for username, pw, role, name, club in demo:
        if not db.one("SELECT id FROM users WHERE username=?", username):
            db.run("INSERT INTO users(username,password_hash,role,display_name,club,created_at) VALUES (?,?,?,?,?,?)",
                   username, hash_password(pw), role, name, club, db.now())
