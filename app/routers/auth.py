from fastapi import Query, APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm

from .. import db
from ..schemas import LoginIn, Token, User
from ..security import check_password, current_user, demo_accounts, make_token, public_user

router = APIRouter(prefix="/api/auth", tags=["1. Log in"])


def _login(username: str, password: str) -> dict:
    user = db.one("SELECT * FROM users WHERE username=?", username.strip())
    if not user or not check_password(password, user["password_hash"]):
        raise HTTPException(401, "Wrong username or password")
    db.audit(user["username"], "login")
    return {"access_token": make_token(user), "token_type": "bearer", "user": public_user(user)}


@router.post("/token", response_model=Token, summary="Log in (form) - used by the Authorize button")
def token(form: OAuth2PasswordRequestForm = Depends()):
    """Standard OAuth2 password flow. In `/docs`, click **Authorize** and use a demo
    account (e.g. `teacher` / `teacher123`) to try every endpoint."""
    return _login(form.username, form.password)


@router.post("/login", response_model=Token, summary="Log in (JSON)")
def login(body: LoginIn):
    """Same as `/token` but takes JSON. Send the returned `access_token` as
    `Authorization: Bearer <token>` on every other request."""
    return _login(body.username, body.password)


@router.get("/me", response_model=User, summary="Who am I?")
def me(user: dict = Depends(current_user)):
    return public_user(user)


@router.get("/demo-accounts", summary="Demo accounts shown on the login page")
def list_demo_accounts(code: str | None = Query(None, description="The access code from the judges' link "
                                                                     "(needed when the site is public)")):
    """Only while `DEMO_USERS=true`: the teacher/HOD/proctor/admin demo logins and one
    club-head login per club, with their demo passwords. Returns `[]` in production,
    and on a public site (`ACCESS_CODE` set) unless the right `code` is given."""
    return demo_accounts(code)
