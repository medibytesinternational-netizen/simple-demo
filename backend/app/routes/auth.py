"""Sign-in, sign-out and the signed-in user (SEC-01).

POST /auth/login         username + password -> session cookie
POST /auth/logout        ends the session and clears the cookie
GET  /auth/me            the signed-in user and what they may do (401 when signed out)
GET  /auth/demo-users    demo staff for quick sign-in      } only when MEDIBYTES_DEMO is on in development;
POST /auth/demo-login    quick sign-in as a demo user      } the routes do not exist otherwise
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import UserAccount
from ..services import auth
from ..services.identity import acting_user
from ..services.timeline import add_audit
from .platform import allowed_actions, user_dict

router = APIRouter()
log = logging.getLogger("medibytes.auth")
LOGIN_FAILED = "Username or password is incorrect."
TOO_MANY = "Too many sign-in attempts. Wait a few minutes and try again."


class LoginRequest(BaseModel):
    # Lengths are capped so a huge body cannot be hashed; the password cap matches auth.MAX_PASSWORD.
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD)


class DemoLoginRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)


def _record(db: Session, request: Request, account: UserAccount | None, ok: bool, method: str) -> None:
    """Login attempts go to the log and the audit trail: the account (never the typed text of an
    unknown username, which is sometimes a password) and the client address. Never the password."""
    who = account.id if account else "(unknown user)"
    client = request.client.host if request.client else "unknown"
    log.info("Sign-in %s for %s from %s (%s)", "succeeded" if ok else "failed", who, client, method)
    add_audit(db, "login_succeeded" if ok else "login_failed", "user", who, actor_type="user" if ok else "anonymous",
              actor_name=account.display_name if ok and account else "Not signed in",
              meta={"client": client, "method": method})
    db.commit()


def _signed_in(db: Session, request: Request, response: Response, account: UserAccount, method: str) -> dict:
    auth.end_session(db, request.cookies.get(auth.COOKIE))  # a new session id at every sign-in
    token = auth.start_session(db, account)
    response.set_cookie(value=token, **auth.cookie_options())
    _record(db, request, account, True, method)
    user = auth.as_user(account)
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    address = request.client.host if request.client else "unknown"
    # SEC-13: checked before the password, so a throttled attempt costs no hashing and reveals nothing.
    wait = auth.LOGIN_THROTTLE.retry_after(address, body.username)
    if wait:
        log.warning("Sign-in throttled from %s", address)
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(wait)})
    account = auth.authenticate(db, body.username, body.password)
    if account is None:
        auth.LOGIN_THROTTLE.failed(address, body.username)
        known = db.scalar(select(UserAccount).where(UserAccount.username == body.username.strip().lower()))
        _record(db, request, known, False, "password")
        raise HTTPException(401, LOGIN_FAILED)
    auth.LOGIN_THROTTLE.succeeded(address, body.username)
    return _signed_in(db, request, response, account, "password")


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth.end_session(db, request.cookies.get(auth.COOKIE))
    options = auth.cookie_options()
    response.delete_cookie(auth.COOKIE, path=options["path"], secure=options["secure"],
                           httponly=True, samesite=options["samesite"])
    return {"ok": True}


@router.get("/auth/me")
def me():
    user = acting_user()
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


if settings.demo_login:

    @router.get("/auth/demo-users")
    def demo_users(db: Session = Depends(get_db)):
        rows = db.scalars(select(UserAccount).where(UserAccount.disabled.is_(False))).all()
        order = {user_id: i for i, user_id in enumerate(u.id for u in auth.USERS)}
        rows = sorted((r for r in rows if r.id in order), key=lambda r: order[r.id])
        return {"users": [user_dict(auth.as_user(r)) for r in rows]}

    @router.post("/auth/demo-login")
    def demo_login(body: DemoLoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
        account = db.get(UserAccount, body.user_id)
        if account is None or account.disabled or account.id not in {u.id for u in auth.USERS}:
            raise HTTPException(401, LOGIN_FAILED)
        return _signed_in(db, request, response, account, "demo")
