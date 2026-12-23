"""Sign in, sign out, and who is signed in. Sign-in and sign-out need no acting user (main.PUBLIC_API_PATHS)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from .. import local_demo
from ..services import auth, identity, login_limits, security_events
from .platform import allowed_actions, user_dict

router = APIRouter()

# One answer for an unknown name, a wrong password or an account with no password set; the cooldown
# answer is the same for every name too, so neither tells whether an account exists.
BAD_SIGN_IN = "Incorrect user name or password"
TOO_MANY = "Too many sign-in attempts. Wait a moment and try again."


class SignIn(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: SignIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if len(body.username) > auth.MAX_USERNAME_LENGTH or len(body.password) > auth.MAX_PASSWORD_LENGTH:
        raise HTTPException(400, "User name or password is too long")
    name = auth.normalise_username(body.username)
    # No client address is used: behind Railway's proxy it is the proxy's, and staff share one anyway.
    device = request.cookies.get(auth.DEVICE_COOKIE)
    nonce = auth.trusted_device(db, body.username, device)
    trusted = nonce is not None
    try:
        login_limits.check(name, nonce)  # a cooling-down key is refused before it waits for a check slot
        with login_limits.hash_slot(trusted=trusted):
            attempt = login_limits.start(name, nonce)  # counted as a failure until the password is right
            user = auth.authenticate(db, body.username, body.password)
    except login_limits.Throttled as exc:
        security_events.record(security_events.SIGN_IN_THROTTLED, name, 429, trusted_device=trusted, retry_after=exc.retry_after)
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    except login_limits.Busy:
        security_events.record(security_events.SIGN_IN_BUSY, name, 503, trusted_device=trusted)
        raise HTTPException(503, "Sign-in is busy. Try again in a few seconds.", headers={"Retry-After": "5"})
    if user is None:
        security_events.record(security_events.SIGN_IN_FAILED, name, 401, trusted_device=trusted,
                               account=lambda: auth.account_id(db, body.username))
        raise HTTPException(401, BAD_SIGN_IN)
    login_limits.succeeded(attempt)
    auth.start_session(db, request.session, user)
    response.set_cookie(
        auth.DEVICE_COOKIE, auth.device_cookie(device, user.id),
        max_age=int(auth.DEVICE_MAX_AGE.total_seconds()), path=auth.DEVICE_COOKIE_PATH,
        httponly=True, samesite="strict", secure=settings.medibytes_env == "production",
    )
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth.end_session(db, request.session)
    # The browser drops anything it cached for this site. Not "storage": that would also erase the theme and other
    # display choices; the app itself removes the open patient and recent-patient data on sign-out (api.ts).
    response.headers["Clear-Site-Data"] = '"cache"'
    return {"ok": True}


class DemoSignIn(BaseModel):
    role: Literal["admin", "senior", "junior", "nurse"]  # anything else is refused before the handler runs


@router.get("/auth/demo")
def demo_roles(request: Request):
    """Whether the sign-in page may offer one-click roles. The answer comes from the server's own configuration and
    this request, never from the browser, and says nothing more than yes or no when it is off."""
    if local_demo.unavailable(settings, request):
        return {"enabled": False}
    return {"enabled": True, "roles": [{"key": key, "label": label, "user_id": user_id} for key, (user_id, label, _) in local_demo.ROLES.items()]}


@router.post("/auth/demo")
def demo_sign_in(body: DemoSignIn, request: Request, db: Session = Depends(get_db)):
    """Start the ordinary signed session for one of the four fixed demo accounts (local development only). Choosing
    another role ends the current session first, so it is audited as a sign-out and a new sign-in."""
    if local_demo.unavailable(settings, request):
        raise HTTPException(403, "Local demo sign-in is not available")
    user_id, _label, backend_role = local_demo.ROLES[body.role]
    user = identity.DIRECTORY.get(user_id)
    if user is None or user.role != backend_role:
        raise HTTPException(403, "Local demo sign-in is not available")  # the account is missing or its role changed
    auth.ensure_staff_row(db, user)  # no password is set: password sign-in still refuses this account
    auth.end_session(db, request.session)
    auth.start_session(db, request.session, user)
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


@router.get("/auth/me")
def me():
    user = identity.acting_user()
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}
