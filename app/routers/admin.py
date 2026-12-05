from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..schemas import User, UserIn
from ..security import hash_password, public_user, require

router = APIRouter(prefix="/api/users", tags=["5. Accounts (admin)"])
admin_only = require("admin")


@router.get("", response_model=list[User], summary="List accounts")
def list_users(_: dict = Depends(admin_only)):
    return [public_user(u) for u in db.all_("SELECT * FROM users ORDER BY role, username")]


@router.post("", response_model=User, status_code=201, summary="Create an account")
def create_user(body: UserIn, admin: dict = Depends(admin_only)):
    """Only an admin can create accounts. There is no public sign-up, so a student
    cannot register as a club head and approve their own certificates."""
    if body.role == "club_head" and not body.club:
        raise HTTPException(422, "Club heads need a club")
    if db.one("SELECT id FROM users WHERE username=?", body.username):
        raise HTTPException(409, "That username is taken")
    uid = db.run("INSERT INTO users(username,password_hash,role,display_name,club,created_at,demo,demo_password) "
                 "VALUES (?,?,?,?,?,?,?,?)", body.username, hash_password(body.password), body.role,
                 body.display_name, body.club, db.now(), int(body.demo), body.password if body.demo else None)
    db.audit(admin["username"], "create_user", {"username": body.username, "role": body.role})
    return public_user(db.one("SELECT * FROM users WHERE id=?", uid))


@router.delete("/{user_id}", status_code=204, summary="Delete an account")
def delete_user(user_id: int, admin: dict = Depends(admin_only)):
    if user_id == admin["id"]:
        raise HTTPException(400, "You cannot delete yourself")
    db.run("DELETE FROM users WHERE id=?", user_id)
    db.audit(admin["username"], "delete_user", {"id": user_id})


@router.get("/audit", summary="Audit log")
def audit_log(limit: int = 200, _: dict = Depends(admin_only)):
    """Who logged in, registered events, uploaded samples or ran checks, newest first."""
    return db.all_("SELECT * FROM audit ORDER BY id DESC LIMIT ?", min(limit, 1000))
