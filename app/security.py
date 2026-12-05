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
import re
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
    out = {k: u[k] for k in ("id", "username", "role", "display_name", "club", "created_at")}
    out["demo"] = bool(u.get("demo"))
    return out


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


DEMO_CLUB_PASSWORD = "club12345"
_GENERIC = {"bmsce", "bms", "student", "students", "chapter", "club", "clubs", "the", "of", "and", "x",
            "society", "council", "literary", "debate", "ieee", "college", "engineering", "team", "forum"}


def short_club_name(club: str) -> str:
    """'BMSCE ACM Student Chapter' -> 'acm', 'INKSANITY - Literary and Debate Society' -> 'inksanity'."""
    words = [w for w in re.findall(r"[a-z0-9]+", (club or "").lower()) if w not in _GENERIC]
    return (words[0] if words else "club")[:20]


def ensure_admin_and_demo_users() -> None:
    """Create the admin, and in demo mode the demo accounts that the login page lists."""
    if not db.one("SELECT id FROM users WHERE username=?", settings.admin_username):
        db.run("INSERT INTO users(username,password_hash,role,display_name,club,created_at) VALUES (?,?,?,?,?,?)",
               settings.admin_username, hash_password(settings.admin_password), "admin", "Administrator",
               None, db.now())
    if not settings.demo_users:
        db.run("UPDATE users SET demo=0, demo_password=NULL")
        return
    if settings.admin_password == "admin123":  # only advertise the admin while it has the documented default
        db.run("UPDATE users SET demo=1, demo_password=? WHERE username=?", "admin123", settings.admin_username)
    demo = [("teacher", "teacher123", "teacher", "Class teacher"),
            ("hod", "hod123", "hod", "Head of Department"),
            ("proctor", "proctor123", "proctor", "Proctor")]
    for username, pw, role, name in demo:
        if not db.one("SELECT id FROM users WHERE username=?", username):
            db.run("INSERT INTO users(username,password_hash,role,display_name,club,created_at,demo,demo_password) "
                   "VALUES (?,?,?,?,?,?,1,?)", username, hash_password(pw), role, name, None, db.now(), pw)
        else:
            db.run("UPDATE users SET demo=1, demo_password=? WHERE username=? AND demo=0", pw, username)
    # Older versions shipped a generic 'clubhead' demo account: remove it while it still has its default password.
    legacy = db.one("SELECT * FROM users WHERE username='clubhead' AND role='club_head'")
    if legacy and check_password("club123", legacy["password_hash"]):
        db.run("DELETE FROM users WHERE id=?", legacy["id"])
    # Older seed runs named club heads 'head.<long club slug>': give them short names like 'acm.head'.
    for u in db.all_("SELECT * FROM users WHERE role='club_head' AND username LIKE 'head.%'"):
        if not check_password(DEMO_CLUB_PASSWORD, u["password_hash"]):
            continue
        new = f"{short_club_name(u['club'] or '')}.head"
        if db.one("SELECT id FROM users WHERE username=?", new):
            new = u["username"].rstrip(".")
        db.run("UPDATE users SET username=?, demo=1, demo_password=? WHERE id=?", new, DEMO_CLUB_PASSWORD, u["id"])


def demo_accounts() -> list[dict]:
    """Accounts shown on the login page (demo mode only)."""
    if not settings.demo_users:
        return []
    order = {"teacher": 0, "hod": 1, "proctor": 2, "admin": 3, "club_head": 4}
    rows = db.all_("SELECT username, role, display_name, club, demo_password FROM users "
                   "WHERE demo=1 AND demo_password IS NOT NULL")
    rows.sort(key=lambda r: (order.get(r["role"], 9), (r["club"] or "").lower(), r["username"]))
    return [{"username": r["username"], "password": r["demo_password"], "role": r["role"],
             "display_name": r["display_name"], "club": r["club"]} for r in rows]
