"""Staff sign-in: Argon2id password hashes in users.password_hash, checked once at sign-in.

No password is created by the app. An operator sets each one with ``python -m app.set_password``;
until then that person cannot sign in (fail closed).

Each sign-in is a user_sessions row. The signed cookie carries only a random 256-bit id and the
hospital; the row, found by the id's SHA-256, decides on every request whether the session still
holds. Logout, a password change or deactivating the user revokes it, and a period with no activity
(SESSION_IDLE_SECONDS) ends it for good, so a copied cookie stops too.

Passwords are NFKC-normalised before hashing and checking; a hash made with older settings or before
normalisation is replaced at the next successful sign-in.

A successful sign-in also gives that browser a device cookie for the account (OWASP "device cookie"):
it never replaces the password; it only lets that browser keep trying while the account is cooling
down for unknown browsers (services/login_limits.py).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
import unicodedata
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..errors import UserFacingError
from ..config import settings
from ..dates import HOSPITAL_TIMEZONE
from ..db_roles import login_can_delete
from ..models import StaffUser, UserSession
from . import identity
from .timeline import add_audit

# OWASP's Argon2id setting: 19 MiB memory, 2 passes, 1 lane.
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
# Checked when no account matches, so an unknown name takes as long as a wrong password.
_DUMMY_HASH = _hasher.hash("not-a-real-password")

# 15 while there is no second factor (NIST SP 800-63B-4). Checked only when a password is set, so an existing
# shorter password keeps working until its owner changes it.
MIN_PASSWORD_LENGTH = 15
# Longer input is refused before any hashing, so a huge "password" cannot be used to load the server.
MAX_PASSWORD_LENGTH = 1024
MAX_USERNAME_LENGTH = 254  # the longest email address


def normalise_username(username: str) -> str:
    return username.strip().lower()


def normalise_password(password: str) -> str:
    """NFKC, so one password typed on any keyboard or system gives the same characters (NIST SP 800-63B-4)."""
    return unicodedata.normalize("NFKC", password)


def check_password_policy(password: str) -> str:
    """The one password rule for every way a password is set. Returns the normalised password to hash; raises
    UserFacingError (never echoing the password) when it does not qualify. Lengths count normalised characters."""
    if len(password) > MAX_PASSWORD_LENGTH:
        raise UserFacingError(f"A password can have at most {MAX_PASSWORD_LENGTH} characters")
    normalised = normalise_password(password)
    if len(normalised) < MIN_PASSWORD_LENGTH:
        raise UserFacingError(f"A password needs at least {MIN_PASSWORD_LENGTH} characters")
    if len(normalised) > MAX_PASSWORD_LENGTH:
        raise UserFacingError(f"A password can have at most {MAX_PASSWORD_LENGTH} characters")
    return normalised


def hash_password(password: str) -> str:
    return _hasher.hash(check_password_policy(password))


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def _needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def _matches(password_hash: str, password: str) -> tuple[bool, bool]:
    """(the password is right, its hash should be replaced). Hashes made before NFKC was applied hold the password as
    typed, so a password that NFKC changes is tried both ways; it is re-hashed in normal form once it matches. The
    dummy hash goes through the same steps, so an unknown name costs as many checks as a known one."""
    normalised = normalise_password(password)
    if _verify(password_hash, normalised):
        return True, _needs_rehash(password_hash)
    if normalised != password and _verify(password_hash, password):
        return True, True
    return False, False


def _account(db: Session, username: str) -> StaffUser | None:
    """The active staff member named by user id or email (any case), with no password check."""
    name = normalise_username(username)
    return db.scalars(
        select(StaffUser).where(
            or_(func.lower(StaffUser.id) == name, func.lower(StaffUser.email) == name),
            StaffUser.is_active.is_(True),
            StaffUser.is_person.is_(True),
        )
    ).first()


def authenticate(db: Session, username: str, password: str) -> identity.User | None:
    """The active staff member named by user id or email, if the password matches; else None."""
    row = _account(db, username)
    if row is None or not row.password_hash:
        _matches(_DUMMY_HASH, password)
        return None
    ok, upgrade = _matches(row.password_hash, password)
    if not ok:
        return None
    if upgrade:
        _store_new_hash(db, row, password)
    return identity.DIRECTORY.get(row.id)


def account_id(db: Session, username: str) -> str | None:
    """The id of the active account a user name names, or None. For security events only, never shown to the user."""
    row = _account(db, username)
    return row.id if row is not None else None


def _store_new_hash(db: Session, row: StaffUser, password: str) -> None:
    """Replace a hash made with older Argon2 settings or before NFKC. The length policy is not applied: an existing
    password keeps working until its owner changes it. A failure keeps the old hash and never blocks the sign-in."""
    try:
        row.password_hash = _hasher.hash(normalise_password(password))
        db.commit()
    except Exception:
        db.rollback()
        logging.getLogger("medibytes.auth").warning("A password hash could not be upgraded; the old one is kept")


# One key signs the session cookie (main.py) and, under its own salt, the device cookie. Unset outside
# production: a random key per process, so both end on restart.
SIGNING_KEY = settings.session_secret or secrets.token_hex(32)

DEVICE_COOKIE = "mb_device"
DEVICE_COOKIE_PATH = "/api/auth/login"  # the browser sends it to sign-in only
DEVICE_MAX_AGE = timedelta(days=30)  # provisional: how long a browser stays trusted after its last sign-in
MAX_DEVICE_ACCOUNTS = 10  # accounts one browser (a shared ward computer) can be trusted for; oldest dropped
_device_signer = URLSafeTimedSerializer(SIGNING_KEY, salt="medibytes.device-cookie")
_epoch = time.time  # replaced in tests


def _device_entries(cookie: str | None) -> dict[str, dict]:
    """The valid entries of a device cookie, user id -> {"n": nonce, "exp": unix time}. A tampered,
    expired, malformed or other-hospital cookie counts as none (never an error)."""
    if not cookie:
        return {}
    try:
        data = _device_signer.loads(cookie, max_age=int(DEVICE_MAX_AGE.total_seconds()))
    except BadSignature:  # includes an expired signature
        return {}
    if not isinstance(data, dict) or data.get("t") != settings.tenant_id or not isinstance(data.get("d"), dict):
        return {}
    now = _epoch()
    return {
        user_id: entry for user_id, entry in data["d"].items()
        if isinstance(entry, dict) and isinstance(entry.get("n"), str) and len(entry["n"]) >= 16
        and isinstance(entry.get("exp"), int) and entry["exp"] > now
    }


def trusted_device(db: Session, username: str, cookie: str | None) -> str | None:
    """This browser's device nonce for the account the user name names, or None (untrusted)."""
    entries = _device_entries(cookie)
    if not entries:
        return None
    row = _account(db, username)
    entry = entries.get(row.id) if row is not None else None
    return entry["n"] if entry else None


def device_cookie(cookie: str | None, user_id: str) -> str:
    """The device cookie after a successful sign-in: this account gets a fresh random nonce and expiry,
    other accounts this browser is trusted for are kept."""
    entries = _device_entries(cookie)
    entries.pop(user_id, None)
    entries[user_id] = {"n": secrets.token_urlsafe(16), "exp": int(_epoch() + DEVICE_MAX_AGE.total_seconds())}
    return _device_signer.dumps({"t": settings.tenant_id, "d": dict(list(entries.items())[-MAX_DEVICE_ACCOUNTS:])})


LAST_SEEN_EVERY = timedelta(minutes=1)  # last_seen_at is written at most this often, not on every request
KEEP_ENDED_SESSIONS = timedelta(days=7)  # expired or revoked rows are deleted this long after they end
CLEANUP_EVERY_SECONDS = 24 * 3600
_next_cleanup = 0.0


def _now() -> datetime:
    """Real time as hospital wall time (how every stored time is kept), never the demo clock."""
    return datetime.now(HOSPITAL_TIMEZONE).replace(tzinfo=None)


def _id_hash(session_id: str) -> bytes:
    return hashlib.sha256(session_id.encode()).digest()


def _this_hospital() -> list:
    # PostgreSQL rows carry tenant_id (db.Base); stated explicitly, so it holds even where RLS is bypassed.
    return [UserSession.tenant_id == settings.tenant_id] if hasattr(UserSession, "tenant_id") else []


def start_session(db: Session, session: dict, user: identity.User) -> None:
    session_id = secrets.token_urlsafe(32)  # 256 random bits
    now = _now()
    db.add(UserSession(id_hash=_id_hash(session_id), user_id=user.id, created_at=now, last_seen_at=now,
                       expires_at=now + timedelta(seconds=settings.session_max_age_seconds)))
    # Nobody is acting yet (the cookie is only set below), so the user is named here. Failed attempts are not audited.
    add_audit(db, "sign_in", "user", user.id, actor_name=user.name, actor_id=user.id)
    db.commit()
    session.clear()
    session.update(sid=session_id, tenant_id=settings.tenant_id)
    if time.monotonic() >= _next_cleanup:
        delete_ended_sessions(db)


def session_user_id(db: Session, session: dict, active: bool = True) -> str | None:
    """The signed-in user id, or None when the session is unknown, expired, revoked, for another
    hospital, idle too long (its end is brought forward, so it stays ended), or its user is no longer active (that
    revokes it).

    ``active`` is False for a background refresh the page made with nobody using it (main.BACKGROUND_HEADER): it is
    checked like any request but does not count as activity. A request can only ever withhold activity, never add it.
    Activity is written at most once a minute, so the idle limit is accurate to about a minute."""
    session_id = session.get("sid")
    if not isinstance(session_id, str) or session.get("tenant_id") != settings.tenant_id:
        return None
    row = db.get(UserSession, _id_hash(session_id))
    now = _now()
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        return None
    if now - row.last_seen_at > timedelta(seconds=settings.session_idle_seconds):
        # Ended for good by bringing its absolute end forward, so raising SESSION_IDLE_SECONDS later cannot revive it.
        # Not a revoke: 0009's CHECK has no "idle" reason. Only if no request recorded activity since it was read.
        db.execute(update(UserSession)
                   .where(UserSession.id_hash == row.id_hash, UserSession.last_seen_at == row.last_seen_at,
                          UserSession.expires_at > now, *_this_hospital())
                   .values(expires_at=now))
        db.commit()
        return None
    user = db.get(StaffUser, row.user_id)
    if user is None or not user.is_active or not user.is_person:
        row.revoked_at, row.revoked_reason = now, "deactivated"
        db.commit()
        return None
    if active and now - row.last_seen_at >= LAST_SEEN_EVERY:
        row.last_seen_at = now
        db.commit()
    return row.user_id


def end_session(db: Session, session: dict) -> None:
    """Logout: revoke this session's row, so a copy of the cookie is refused too, and clear the cookie."""
    session_id = session.get("sid")
    if isinstance(session_id, str):
        row = db.get(UserSession, _id_hash(session_id))
        if row is not None and row.revoked_at is None:
            row.revoked_at, row.revoked_reason = _now(), "logout"
            person = identity.DIRECTORY.get(row.user_id)
            add_audit(db, "sign_out", "user", row.user_id, actor_name=person.name if person else row.user_id, actor_id=row.user_id)
            db.commit()
    session.clear()


def revoke_user_sessions(db: Session, user_id: str, reason: str) -> None:
    """Revoke every open session of one user. The caller commits."""
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None), *_this_hospital())
        .values(revoked_at=_now(), revoked_reason=reason)
    )


def delete_ended_sessions(db: Session) -> int:
    """Delete sessions that expired or were revoked more than KEEP_ENDED_SESSIONS ago. Runs at start-up
    and at most once a day after a sign-in, so no scheduler is needed."""
    global _next_cleanup
    _next_cleanup = time.monotonic() + CLEANUP_EVERY_SECONDS
    if not login_can_delete(db):
        return 0  # the production login has no DELETE; ended sessions are inert, `python -m app.purge_ended_sessions` removes them
    cutoff = _now() - KEEP_ENDED_SESSIONS
    result = db.execute(
        delete(UserSession).where(or_(UserSession.expires_at < cutoff, UserSession.revoked_at < cutoff), *_this_hospital())
    )
    db.commit()
    return result.rowcount


def ensure_staff_row(db: Session, person: identity.User) -> None:
    """A starter account has a users row on SQLite only once a password is set, and a session is checked against that
    row. Local demo sign-in needs the row but sets no password. An existing row is left exactly as it is (an Admin may
    have deactivated it); the caller commits."""
    if db.get(StaffUser, person.id) is None:
        db.add(StaffUser(id=person.id, display_name=person.name, role=person.role, is_person=True, is_active=True))
        db.flush()


def set_password(db: Session, user_id: str, password: str) -> None:
    """Store a new Argon2id hash for a staff member, adding their users row if it is not there yet.
    Every session the person has open is revoked in the same transaction."""
    person = identity.DIRECTORY.get(user_id)
    if person is None:
        raise UserFacingError(f"Unknown staff member {user_id}")
    row = db.get(StaffUser, user_id)
    if row is None:
        row = StaffUser(id=person.id, display_name=person.name, role=person.role, is_person=True, is_active=True)
        db.add(row)
    row.password_hash = hash_password(password)
    revoke_user_sessions(db, user_id, "password_change")
    # Only the operator command line changes a password, so there is no acting user: the entry says so, and
    # names whose password it was. The password itself is never recorded.
    add_audit(db, "password_change", "user", user_id, actor_type="system", actor_name="Operator command line")
    db.commit()
