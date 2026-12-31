"""Sign in, sign out, and who is signed in; from Phase 2 also the authenticator step, password change, reset codes
and re-authentication. Sign-in, its authenticator step, reset-code use and sign-out need no acting user
(main.PUBLIC_API_PATHS).

Sign-in with an authenticator is two requests. The right password does not start a session: it puts a pending
step in the signed session cookie (who, which name was typed, when; plus the new seed when setting up), valid for
MFA_PENDING_SECONDS, and the session starts only when POST /auth/login/mfa gets a right code. The sign-in attempt
stays counted in the throttle until then, and every code tried is counted too, so the right password cannot be
used to get unlimited code guesses. The path is under /api/auth/login so the browser sends its device cookie.

A passkey (Phase 3 D) is the other way to finish that same pending step: POST /auth/login/passkey/options gives a
single-use challenge for the person whose password was right, and POST /auth/login/passkey checks the response, is
counted in the same throttle and starts the session through the same _signed_in. It is never a sign-in on its own."""

from __future__ import annotations

import hmac
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db, release_if_read_only
from .. import local_demo
from ..errors import UserFacingError
from ..services import auth, identity, login_limits, mfa, passkeys, password_reset, security_events, user_notices
from .platform import allowed_actions, user_dict

STRICT = ConfigDict(extra="forbid")
router = APIRouter()

# One answer for an unknown name, a wrong password or an account with no password set; the cooldown
# answer is the same for every name too, so neither tells whether an account exists.
BAD_SIGN_IN = "Incorrect user name or password"
TOO_MANY = "Too many sign-in attempts. Wait a moment and try again."
BAD_CODE = "That code is not right. Try the current code from your authenticator app, or a backup code"
SIGN_IN_AGAIN = "Sign in again"
MFA_PENDING_SECONDS = 5 * 60  # time to type the authenticator code after the right password
MFA_SETUP_SECONDS = 10 * 60  # time to finish setting up an authenticator while signed in
WRONG_PASSWORD = "Your current password is not right"


class SignIn(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    username: str
    password: str


@router.post("/auth/login")
def login(body: SignIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if len(body.username) > auth.MAX_USERNAME_LENGTH or len(body.password) > auth.MAX_PASSWORD_LENGTH:
        raise HTTPException(400, "User name or password is too long")
    name = auth.normalise_username(body.username)
    key = auth.throttle_key(db, body.username)  # id and email of one account share one budget
    # No client address is used: behind Railway's proxy it is the proxy's, and staff share one anyway.
    device = request.cookies.get(auth.DEVICE_COOKIE)
    nonce = auth.trusted_device(db, body.username, device)
    trusted = nonce is not None
    release_if_read_only(db)  # the counter opens its own connection: holding this one too can drain the pool
    try:
        # Counted (a shared database write) before waiting for a check slot, so a slot is held only for the hash;
        # a cooling-down key is refused here without one. An attempt refused as busy stays counted.
        attempt = login_limits.start(key, nonce)  # counted as a failure until the password is right
        with login_limits.hash_slot(trusted=trusted):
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
    failed = _failures_before(key, attempt)  # read before a success clears the count (ASVS 6.3.5)
    step = mfa.sign_in_step(db, user)
    if step is None:
        if mfa.mode() == "log" and mfa.required_for(user):
            security_events.record_account_event(security_events.MFA_NOT_ENROLLED, account=user.id, outcome="allowed")
        login_limits.succeeded(attempt)
        return _signed_in(db, request, response, user, device, "password", failed, not attempt.trusted)
    # The password was right but a code is still needed: no session yet, and the attempt stays counted. A session
    # already open in this browser ends here, as at any sign-in.
    auth.end_session(db, request.session)
    request.session.update(mfa_user=user.id, mfa_name=key, mfa_at=int(time.time()), tenant_id=settings.tenant_id,
                           mfa_cred=auth.credential_fingerprint(db, user.id), mfa_failed=failed)
    if step == "setup":
        seed = mfa.new_seed()
        request.session["mfa_setup"] = mfa.seed_text(seed)
        return {"mfa": "setup", "secret": mfa.seed_text(seed), "uri": mfa.provisioning_uri(seed, user.id)}
    # Only after the right password: whether this person can finish with a passkey as well as a code.
    return {"mfa": "verify", "passkey": passkeys.available() and bool(passkeys.usable(db, user.id))}


def _failures_before(name: str, attempt: login_limits.Attempt) -> int:
    """Failed sign-in attempts on this user name in the throttle's current run, before this right one (ASVS 6.3.5).
    Counted only from browsers not remembered for the account (a remembered browser's own typos are its owner's).
    0 when notices are off or the count cannot be read: a notice never stops a sign-in."""
    if not user_notices.enabled():
        return 0
    try:
        counted = login_limits.recent_failures(name)
    except Exception:
        logging.getLogger("medibytes.auth").warning("Failed sign-in attempts could not be counted for a notice")
        return 0
    return max(counted - (0 if attempt.trusted else 1), 0)  # an untrusted attempt counts itself until it succeeds


def _pending_failures(session: dict) -> int:
    """The count taken at the password step of a sign-in that needed a second step (signed cookie, set by login)."""
    failed = session.get("mfa_failed")
    return failed if isinstance(failed, int) and failed > 0 else 0


def _signed_in(db: Session, request: Request, response: Response, user: identity.User, device: str | None,
               method: str, failed: int = 0, run_ended: bool = False) -> dict:
    user = auth.start_session(db, request.session, user, method=method)  # the role in force now
    user_notices.after_failures(db, user.id, failed, run_ended)  # ASVS 6.3.5; never raises
    response.set_cookie(
        auth.DEVICE_COOKIE, auth.device_cookie(device, user.id),
        max_age=int(auth.DEVICE_MAX_AGE.total_seconds()), path=auth.DEVICE_COOKIE_PATH,
        httponly=True, samesite="strict", secure=auth.SECURE_COOKIES,
    )
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


class Code(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    code: str = Field(max_length=64)


def _pending(db: Session, session: dict) -> identity.User | None:
    """The person whose password was right and who still owes a code, or None if there is none, it ran out, or the
    password has changed since (a reset must also end a sign-in left half-way by whoever had the old password)."""
    at = session.get("mfa_at")
    if session.get("tenant_id") != settings.tenant_id or not isinstance(at, int) or not 0 <= time.time() - at <= MFA_PENDING_SECONDS:
        return None
    user = identity.DIRECTORY.get(session.get("mfa_user") or "")
    if user is None or not hmac.compare_digest(str(session.get("mfa_cred") or ""), auth.credential_fingerprint(db, user.id)):
        return None
    return user


@router.post("/auth/login/mfa")
def login_mfa(body: Code, request: Request, response: Response, db: Session = Depends(get_db)):
    """The second step: a code from the authenticator app, or a backup code; when setting up, the first code from
    the new app, which also returns the backup codes (shown once)."""
    user = _pending(db, request.session)
    if user is None:
        request.session.clear()
        raise HTTPException(401, SIGN_IN_AGAIN)
    name = request.session.get("mfa_name") or user.id
    device = request.cookies.get(auth.DEVICE_COOKIE)
    nonce = auth.trusted_device(db, name, device)
    release_if_read_only(db)  # as in login
    try:
        attempt = login_limits.start(name, nonce)  # every code tried counts, until one is right
    except login_limits.Throttled as exc:
        security_events.record(security_events.SIGN_IN_THROTTLED, name, 429, trusted_device=nonce is not None, retry_after=exc.retry_after)
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    setup = request.session.get("mfa_setup")
    codes = None
    if isinstance(setup, str):
        try:
            codes = mfa.confirm_setup(db, user.id, mfa.seed_from_text(setup), body.code)
        except mfa.AlreadyEnrolled:  # set up in another session meanwhile: sign in again and use that app
            request.session.clear()
            raise HTTPException(401, SIGN_IN_AGAIN) from None
        ok, method = codes is not None, "password_totp"
    else:
        kind = mfa.verify(db, user.id, body.code)
        ok, method = kind is not None, "password_backup_code" if kind == "backup" else "password_totp"
    if not ok:
        security_events.record_account_event(security_events.MFA_FAILED, account=user.id, status=401)
        raise HTTPException(401, BAD_CODE)
    login_limits.succeeded(attempt)
    result = _signed_in(db, request, response, user, device, method,  # start_session clears the pending step
                        _pending_failures(request.session), not attempt.trusted)
    if codes is not None:
        result["backup_codes"] = codes
    return result


BAD_PASSKEY = "That passkey could not be verified. Try again, or use your authenticator app or a backup code"
PASSKEY_BLOCKED = ("That passkey has been blocked because it may have been copied. Use your authenticator app or a "
                   "backup code, and ask an Admin to check it")


class PasskeyResponse(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    credential: dict


@router.post("/auth/login/passkey/options")
def login_passkey_options(request: Request, db: Session = Depends(get_db)):
    """A challenge for the second step, for the person whose password was right. Not counted: it proves nothing."""
    user = _pending(db, request.session)
    if user is None or request.session.get("mfa_setup"):
        request.session.clear()
        raise HTTPException(401, SIGN_IN_AGAIN)
    if not passkeys.available():
        raise HTTPException(409, "Passkeys are not available. Use your authenticator app or a backup code")
    try:
        challenge_id, options = passkeys.sign_in_options(db, user)
    except passkeys.PasskeyError as exc:
        raise HTTPException(409, str(exc)) from None
    request.session["passkey_challenge"] = challenge_id
    return {"options": options}


@router.post("/auth/login/passkey")
def login_passkey(body: PasskeyResponse, request: Request, response: Response, db: Session = Depends(get_db)):
    """The second step with a passkey: counted in the shared throttle like a code, until it is right."""
    user = _pending(db, request.session)
    if user is None or request.session.get("mfa_setup"):
        request.session.clear()
        raise HTTPException(401, SIGN_IN_AGAIN)
    if not passkeys.available():
        raise HTTPException(409, "Passkeys are not available. Use your authenticator app or a backup code")
    challenge_id = request.session.pop("passkey_challenge", None)  # one try per challenge, whatever happens
    name = request.session.get("mfa_name") or user.id
    device = request.cookies.get(auth.DEVICE_COOKIE)
    nonce = auth.trusted_device(db, name, device)
    release_if_read_only(db)  # as in login
    try:
        attempt = login_limits.start(name, nonce)  # every passkey response tried counts, until one is right
    except login_limits.Throttled as exc:
        security_events.record(security_events.SIGN_IN_THROTTLED, name, 429, trusted_device=nonce is not None, retry_after=exc.retry_after)
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    result = passkeys.authenticate(db, user.id, challenge_id, body.credential)
    if result != "ok":
        if result == "invalid":
            security_events.record_account_event(security_events.MFA_FAILED, account=user.id, status=401)
        raise HTTPException(401, PASSKEY_BLOCKED if result == "rollback" else BAD_PASSKEY)
    login_limits.succeeded(attempt)
    return _signed_in(db, request, response, user, device, "password_passkey",  # clears the pending step
                      _pending_failures(request.session), not attempt.trusted)


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth.end_session(db, request.session)
    # The browser drops anything it cached for this site. Not "storage": that would also erase the theme and other
    # display choices; the app itself removes the open patient and recent-patient data on sign-out (api.ts).
    response.headers["Clear-Site-Data"] = '"cache"'
    return {"ok": True}


class DemoSignIn(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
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
    user = auth.start_session(db, request.session, user, method="local_demo")
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


@router.get("/auth/me")
def me():
    user = identity.acting_user()
    return {"user": user_dict(user), "allowed_actions": allowed_actions(user)}


# ---------- signed in: password, re-authentication, authenticator ----------

class PasswordCheck(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)


class PasswordChange(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    current_password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)


def _check_own_password(db: Session, user: identity.User, password: str) -> None:
    """Throttled on the person's own signed-in counter, so a session left open cannot be used to guess the password,
    and wrong guesses at the sign-in screen cannot lock them out of it. A signed-in check uses the trusted
    password-check slots, so a flood of unknown sign-in names cannot crowd it out either."""
    try:
        attempt = login_limits.start_signed_in(user.id)
        with login_limits.hash_slot(trusted=True):
            ok = auth.password_is_right(db, user.id, password)
    except login_limits.Throttled as exc:
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    except login_limits.Busy:
        raise HTTPException(503, "Busy. Try again in a few seconds.", headers={"Retry-After": "5"})
    if not ok:
        raise HTTPException(400, WRONG_PASSWORD)
    login_limits.succeeded(attempt)


@router.post("/auth/reauth")
def reauthenticate(body: PasswordCheck, request: Request, db: Session = Depends(get_db)):
    """Re-enter the password: high-risk Admin actions are allowed for REAUTH_SECONDS, in this session only."""
    user = identity.acting_user()
    try:
        _check_own_password(db, user, body.password)
    except HTTPException as exc:
        security_events.record_account_event(security_events.REAUTH_FAILED, account=user.id, status=exc.status_code)
        raise
    if not auth.mark_reauthenticated(db, request.session):
        raise HTTPException(403, "Sign in with a password to do this")
    return {"ok": True, "valid_seconds": auth.REAUTH_SECONDS}


@router.post("/auth/password")
def change_password(body: PasswordChange, request: Request, db: Session = Depends(get_db)):
    """Change one's own password: the current one is required; every other session of the person ends."""
    user = identity.acting_user()
    if not isinstance(request.session.get("sid"), str):
        raise HTTPException(403, "Sign in with a password to change it")
    _check_own_password(db, user, body.current_password)
    auth.change_own_password(db, request.session, user.id, body.new_password)
    return {"ok": True}


class ResetWithCode(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    username: str = Field(max_length=auth.MAX_USERNAME_LENGTH)
    code: str = Field(max_length=128)
    new_password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)


@router.post("/auth/reset")
def reset_with_code(body: ResetWithCode, db: Session = Depends(get_db)):
    """Set a new password with an Admin-issued code (no e-mail). Throttled by the name typed, on its own counter, so
    wrong sign-ins by anyone cannot stop the person from using their code."""
    name = auth.normalise_username(body.username)
    key = auth.throttle_key(db, body.username)  # id and email: one budget
    release_if_read_only(db)  # as in login
    try:
        attempt = login_limits.start_reset(key)
    except login_limits.Throttled as exc:
        security_events.record(security_events.SIGN_IN_THROTTLED, name, 429, trusted_device=False, retry_after=exc.retry_after)
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    user_id = password_reset.use(db, body.username, body.code, body.new_password)
    if user_id is None:
        security_events.record_account_event(security_events.RESET_CODE_FAILED, account=auth.account_id(db, body.username), status=400)
        raise HTTPException(400, password_reset.INVALID)
    login_limits.succeeded(attempt)
    return {"ok": True}


@router.get("/auth/mfa")
def mfa_status(db: Session = Depends(get_db)):
    return mfa.status(db, identity.acting_user())


class CurrentCode(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    code: str | None = Field(default=None, max_length=64)


NEED_CURRENT_CODE = "Enter a current code from your authenticator app, or a backup code"


def _prove_current_factor(db: Session, user: identity.User, body: CurrentCode | None) -> bool:
    """Someone with an authenticator or a passkey must show a code (authenticator or backup code) to replace or add a
    second factor or get new backup codes, so a known password and an open session are not enough to take the second
    factor over. Throttled with the person's other code checks, apart from their password. True when a code was checked, False when
    there is no second factor yet (first-time setup, as approved in Phase 2)."""
    if not mfa.has_second_factor(db, user.id):
        return False
    if body is None or not body.code or not body.code.strip():
        raise HTTPException(400, NEED_CURRENT_CODE)
    try:
        attempt = login_limits.start_signed_in_code(user.id)
    except login_limits.Throttled as exc:
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    if mfa.verify(db, user.id, body.code) is None:
        security_events.record_account_event(security_events.MFA_FAILED, account=user.id, status=400)
        raise HTTPException(400, BAD_CODE)
    login_limits.succeeded(attempt)
    return True


@router.post("/auth/mfa/setup", dependencies=[Depends(auth.require_recent_password)])
def mfa_setup(request: Request, body: CurrentCode | None = None, db: Session = Depends(get_db)):
    """Start setting up (or replacing) one's authenticator: a new seed, kept in the signed cookie until confirmed.
    Replacing one needs a current code from it first (_prove_current_factor)."""
    if mfa.mode() == "off":
        raise HTTPException(409, "Two-step sign-in is switched off for this hospital")
    user = identity.acting_user()
    proved = _prove_current_factor(db, user, body)
    seed = mfa.new_seed()
    request.session.update(mfa_setup=mfa.seed_text(seed), mfa_setup_at=int(time.time()), mfa_setup_proved=proved)
    return {"secret": mfa.seed_text(seed), "uri": mfa.provisioning_uri(seed, user.id)}


@router.post("/auth/mfa/confirm")
def mfa_confirm(body: Code, request: Request, db: Session = Depends(get_db)):
    """Finish setting up with the first code from the app; returns the backup codes, shown once."""
    user = identity.acting_user()
    seed, at = request.session.get("mfa_setup"), request.session.get("mfa_setup_at")
    if not isinstance(seed, str) or not isinstance(at, int) or not 0 <= time.time() - at <= MFA_SETUP_SECONDS:
        raise HTTPException(409, "Start setting up the authenticator again")
    try:
        attempt = login_limits.start_signed_in_code(user.id)
    except login_limits.Throttled as exc:
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    try:
        # Replaces a confirmed authenticator only if setup began with a current code from it.
        codes = mfa.confirm_setup(db, user.id, mfa.seed_from_text(seed), body.code,
                                  may_replace=request.session.get("mfa_setup_proved") is True)
    except mfa.AlreadyEnrolled:
        for key in ("mfa_setup", "mfa_setup_at", "mfa_setup_proved"):
            request.session.pop(key, None)
        raise HTTPException(409, "Start setting up the authenticator again") from None
    if codes is None:
        raise HTTPException(400, BAD_CODE)
    login_limits.succeeded(attempt)
    for key in ("mfa_setup", "mfa_setup_at", "mfa_setup_proved"):
        request.session.pop(key, None)
    return {"backup_codes": codes}


@router.post("/auth/mfa/backup-codes", dependencies=[Depends(auth.require_recent_password)])
def mfa_new_backup_codes(body: CurrentCode | None = None, db: Session = Depends(get_db)):
    user = identity.acting_user()
    _prove_current_factor(db, user, body)
    try:
        return {"backup_codes": mfa.regenerate_backup_codes(db, user.id)}
    except mfa.MfaError as exc:
        raise UserFacingError(str(exc)) from None


# ---------- Phase 3 D: one's own passkeys ----------

class NewPasskey(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    credential: dict
    name: str = Field(default="", max_length=passkeys.MAX_NAME_LENGTH)


class PasskeyRemoval(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    id: str = Field(max_length=64)
    code: str | None = Field(default=None, max_length=64)  # last second factor: authenticator or backup code
    credential: dict | None = None  # last second factor: or the passkey itself (challenge from confirm-options)


LAST_FACTOR = ("This is your last second factor. Confirm with a current code from your authenticator app, a backup "
               "code, or this passkey")


def _passkeys_ready() -> None:
    if not passkeys.available():
        raise HTTPException(409, "Passkeys are not switched on for this hospital")


@router.get("/auth/passkeys")
def my_passkeys(db: Session = Depends(get_db)):
    """One's own passkeys: name, when added and last used, the kind, and whether it is blocked. No key material."""
    user = identity.acting_user()
    return {"passkeys": [passkeys.describe(row) for row in passkeys.registered(db, user.id)],
            "available": passkeys.available(), "this_computer_allowed": passkeys.platform_allowed(db, user.id)}


@router.post("/auth/passkeys/options", dependencies=[Depends(auth.require_recent_password)])
def passkey_registration_options(request: Request, body: CurrentCode | None = None, db: Session = Depends(get_db)):
    """Start adding a passkey: the password re-entered in the last five minutes and, for someone who already has an
    authenticator or a passkey, a current code or an unused backup code (used up here)."""
    _passkeys_ready()
    user = _own_session(request)  # a real signed-in session, never the test harness's header identity
    _prove_current_factor(db, user, body)
    try:
        challenge_id, options = passkeys.registration_options(db, user)
    except passkeys.PasskeyError as exc:
        raise HTTPException(409, str(exc)) from None
    request.session["passkey_register"] = challenge_id
    return {"options": options}


@router.post("/auth/passkeys", dependencies=[Depends(auth.require_recent_password)])
def add_passkey(body: NewPasskey, request: Request, db: Session = Depends(get_db)):
    """Finish adding a passkey with the browser's response. The first second factor also returns backup codes."""
    _passkeys_ready()
    user = _own_session(request)
    challenge_id = request.session.pop("passkey_register", None)
    try:
        codes = passkeys.register(db, user, challenge_id, body.credential, body.name)
    except passkeys.PolicyRefused as exc:
        raise HTTPException(403, str(exc)) from None
    except passkeys.PasskeyError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "backup_codes": codes} if codes else {"ok": True}


@router.post("/auth/passkeys/confirm-options", dependencies=[Depends(auth.require_recent_password)])
def passkey_confirm_options(request: Request, db: Session = Depends(get_db)):
    """A challenge to confirm removing one's last second factor with the passkey itself."""
    _passkeys_ready()
    user = _own_session(request)
    try:
        challenge_id, options = passkeys.sign_in_options(db, user)
    except passkeys.PasskeyError as exc:
        raise HTTPException(409, str(exc)) from None
    request.session["passkey_confirm"] = challenge_id
    return {"options": options}


def _confirm_last_factor(db: Session, request: Request, user: identity.User, body: PasskeyRemoval) -> None:
    """Removing the only second factor left (no authenticator app, no other passkey) needs more than the password,
    or a known password and an open session could turn two-step sign-in off. Throttled like every code check."""
    challenge_id = request.session.pop("passkey_confirm", None)
    if body.credential is None and not (body.code and body.code.strip()):
        raise HTTPException(400, LAST_FACTOR)
    try:
        attempt = login_limits.start_signed_in_code(user.id)
    except login_limits.Throttled as exc:
        raise HTTPException(429, TOO_MANY, headers={"Retry-After": str(exc.retry_after)})
    if body.credential is not None:
        ok = passkeys.available() and passkeys.authenticate(db, user.id, challenge_id, body.credential) == "ok"
    else:
        ok = mfa.verify(db, user.id, body.code) is not None
    if not ok:
        security_events.record_account_event(security_events.MFA_FAILED, account=user.id, status=400)
        raise HTTPException(400, "That did not confirm it. " + LAST_FACTOR)
    login_limits.succeeded(attempt)


@router.post("/auth/passkeys/remove", dependencies=[Depends(auth.require_recent_password)])
def remove_passkey(body: PasskeyRemoval, request: Request, db: Session = Depends(get_db)):
    """Remove one of one's own passkeys; every other session ends, this one stays. 404 for anyone else's. The last
    second factor also needs a current code, a backup code or the passkey itself (_confirm_last_factor)."""
    user = _own_session(request)
    mine = passkeys.registered(db, user.id)
    if body.id not in {row.id for row in mine}:
        raise HTTPException(404, "No such passkey")
    confirmed = not mfa.is_enrolled(db, user.id) and len(mine) == 1
    if confirmed:
        _confirm_last_factor(db, request, user, body)
    # Then lock and count again: two removals at once must not both have seen "one more left" and skipped the check.
    # Locked only after the code check, which writes the throttle in its own session (SQLite has one write lock).
    auth.lock_account(db, user.id)
    if not confirmed and not mfa.is_enrolled(db, user.id) and len(passkeys.registered(db, user.id)) <= 1:
        raise HTTPException(409, "That is now your last second factor. " + LAST_FACTOR)
    if not passkeys.remove_own(db, request.session, user.id, body.id):
        raise HTTPException(404, "No such passkey")
    return {"ok": True}


# ---------- ASVS 6.3.5 / 6.3.7: one's own sign-in security notices ----------

NOTICE_GONE = "That notice was already dismissed"


@router.get("/auth/notices")
def my_notices(db: Session = Depends(get_db)):
    """The signed-in person's own open notices (credential changes, failed attempts). Nobody can read another's."""
    return {"notices": user_notices.open_for(db, identity.acting_user().id)}


class NoticeHandle(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    id: str = Field(max_length=64)


@router.post("/auth/notices/dismiss")
def dismiss_my_notice(body: NoticeHandle, db: Session = Depends(get_db)):
    """Dismiss one of one's own notices; another person's id answers exactly like one that does not exist."""
    if not user_notices.dismiss(db, identity.acting_user().id, body.id):
        raise HTTPException(404, NOTICE_GONE)
    return {"ok": True}


# ---------- Phase 3: one's own sessions ----------

SESSION_ENDED = "That session has already ended"


def _own_session(request: Request) -> identity.User:
    """The signed-in person, from a real session (the test harness's header identity has none to show or keep)."""
    if not isinstance(request.session.get("sid"), str):
        raise HTTPException(403, "Sign in with a password to do this")
    return identity.acting_user()


@router.get("/auth/sessions")
def my_sessions(request: Request, db: Session = Depends(get_db)):
    """One's own open sessions: when each was signed into and last active, when it ends, how it was signed into, and
    which is this browser. Never an id, address or browser detail."""
    user = _own_session(request)
    return {"sessions": auth.list_own_sessions(db, request.session, user.id)}


@router.post("/auth/sessions/end-others", dependencies=[Depends(auth.require_recent_password)])
def end_my_other_sessions(request: Request, db: Session = Depends(get_db)):
    """Sign out every other session of one's own; this one stays signed in."""
    user = _own_session(request)
    return {"ended": auth.end_other_sessions(db, request.session, user.id)}


class SessionHandle(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    handle: str = Field(max_length=64)


@router.post("/auth/sessions/end", dependencies=[Depends(auth.require_recent_password)])
def end_my_session(body: SessionHandle, request: Request, db: Session = Depends(get_db)):
    """Sign out one other session of one's own. This browser's own session is ended with sign out, not here. The
    handle travels in the body, never the path, so it is not in the audit entry's request path or access logs."""
    user = _own_session(request)
    try:
        ended = auth.end_own_session(db, request.session, user.id, body.handle)
    except auth.CurrentSession:
        raise HTTPException(400, "This is the session you are using: sign out instead") from None
    if not ended:
        raise HTTPException(404, SESSION_ENDED)
    return {"ended": 1}
