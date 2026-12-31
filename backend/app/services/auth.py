"""Staff sign-in: Argon2id password hashes in users.password_hash, checked once at sign-in.

No password is created by the app. An operator sets each one with ``python -m app.set_password``;
until then that person cannot sign in (fail closed).

Each sign-in is a user_sessions row. The signed cookie carries only a random 256-bit id and the
hospital; the row, found by the id's SHA-256, decides on every request whether the session still
holds. Logout, a password change or deactivating the user revokes it, and a period with no activity
(SESSION_IDLE_SECONDS) ends it for good, so a copied cookie stops too.

Each session also records the role it was granted (Phase 3). The role in force is checked against it on every
request; if they differ, every session of that person ends (role_change). In clinical mode the role in force is the
users row (changed by ``python -m app.set_role``, or directly in SQL); otherwise it is the list in code. People see
and end their own other sessions from "Your sessions" (list_own_sessions, end_own_session, end_other_sessions).

Passwords are NFKC-normalised before hashing and checking; a hash made with older settings or before
normalisation is replaced at the next successful sign-in.

A successful sign-in also gives that browser a device cookie for the account (OWASP "device cookie"):
it never replaces the password; it only lets that browser keep trying while the account is cooling
down for unknown browsers (services/login_limits.py).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
import unicodedata
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import delete, func, or_, select, update
from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from ..errors import UserFacingError
from ..config import settings
from ..dates import HOSPITAL_TIMEZONE
from ..db_roles import login_can_delete
from ..models import StaffUser, UserSession
from . import breached_passwords, identity, password_pepper, security_events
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


CONTEXT_MESSAGE = ("This password is mostly made of your own name or user id, the hospital's words or the product name. "
                   f"Add at least {MIN_PASSWORD_LENGTH} characters of your own")
_PRODUCT_WORDS = frozenset({"medibytes"})
_MIN_CONTEXT_WORD = 3  # shorter pieces of a name ("dr", "u") are not context words; removing them would refuse anything
BREACHED_MESSAGE = "This password appears in a list of passwords exposed in data breaches. Choose a different one"


def check_password_policy(password: str, account: str | None = None) -> str:
    """The one password rule for every way a password is set. Returns the normalised password to hash; raises
    UserFacingError (never echoing the password) when it does not qualify. Lengths count normalised characters.
    Refused when it is mostly context words (relies_on_context_words), and screened against the offline breached
    list (services/breached_passwords.py) per BREACHED_PASSWORDS_MODE. ``account`` is the person's id: their own
    id and name are context words, and it names whose password it was in a security event."""
    if len(password) > MAX_PASSWORD_LENGTH:
        raise UserFacingError(f"A password can have at most {MAX_PASSWORD_LENGTH} characters")
    normalised = normalise_password(password)
    if len(normalised) < MIN_PASSWORD_LENGTH:
        raise UserFacingError(f"A password needs at least {MIN_PASSWORD_LENGTH} characters")
    if len(normalised) > MAX_PASSWORD_LENGTH:
        raise UserFacingError(f"A password can have at most {MAX_PASSWORD_LENGTH} characters")
    if relies_on_context_words(normalised, account):
        raise UserFacingError(CONTEXT_MESSAGE)
    if breached_passwords.is_breached(normalised):
        enforce = settings.breached_passwords_mode == "enforce"
        security_events.record_account_event(security_events.BREACHED_PASSWORD, account=account,
                                             outcome="refused" if enforce else "accepted")
        if enforce:
            raise UserFacingError(BREACHED_MESSAGE)
    return normalised


def _context_words(account: str | None) -> set[str]:
    """The product name, the configured hospital words and the person's own id and name, whole and in parts."""
    words = {normalise_password(w).casefold() for w in _PRODUCT_WORDS | settings.password_context_words}
    person = identity.DIRECTORY.get(account) if account else None
    for text in filter(None, (account, person.name if person else None)):
        folded = normalise_password(text).casefold()
        words.add(folded)
        words.update(re.split(r"[\W_]+", folded))
    return {w for w in words if len(w) >= _MIN_CONTEXT_WORD}


def relies_on_context_words(normalised: str, account: str | None = None) -> bool:
    """ASVS 6.2.11: whether the password, with every context word taken out (any case), is shorter than the minimum.
    A long passphrase that happens to contain a ward or a name still has enough of its own and is accepted."""
    rest = normalised.casefold()
    for word in sorted(_context_words(account), key=len, reverse=True):
        rest = rest.replace(word, "")
    return len(rest) < MIN_PASSWORD_LENGTH


def hash_password(password: str, account: str | None = None) -> str:
    return _hasher.hash(check_password_policy(password, account))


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
    ok, upgrade = _check(row, password)
    if not ok:
        return None
    if upgrade:
        _store_new_hash(db, row, password)
    identity.refresh_if_changed(row)  # clinical mode: staff added or reactivated since start-up are found (AZ-17)
    return identity.DIRECTORY.get(row.id)


def _check(row: StaffUser, password: str) -> tuple[bool, bool]:
    """_matches on the row's hash, opened from its pepper. A sealed hash that cannot be opened (its key missing or the
    check failing) never matches, at the cost of a wrong password. Upgrade also when the pepper wants a re-seal."""
    plain = password_pepper.unseal(row.id, row.password_hash)
    if plain is None:
        _matches(_DUMMY_HASH, password)
        return False, False
    ok, upgrade = _matches(plain, password)
    return ok, ok and (upgrade or password_pepper.needs_reseal(row.password_hash))


def credential_fingerprint(db: Session, user_id: str) -> str:
    """A keyed digest of the stored password hash: it changes whenever the password is set, changed or reset. Kept in
    the half-finished sign-in (between password and second step), so a password change ends that sign-in too."""
    tenant = [StaffUser.tenant_id == settings.tenant_id] if hasattr(StaffUser, "tenant_id") else []
    stored = db.scalar(select(StaffUser.password_hash).where(StaffUser.id == user_id, *tenant)) or ""
    return hmac.new(SIGNING_KEY.encode(), f"medibytes.pending-sign-in\n{stored}".encode(), hashlib.sha256).hexdigest()


def lock_account(db: Session, user_id: str) -> None:
    """Take the person's users-row lock until this request ends (a no-op UPDATE), so two requests that each count
    the person's factors and then remove one run one after the other, not side by side."""
    tenant = [StaffUser.tenant_id == settings.tenant_id] if hasattr(StaffUser, "tenant_id") else []
    db.execute(update(StaffUser).where(StaffUser.id == user_id, *tenant).values(is_active=StaffUser.is_active))


def throttle_key(db: Session, username: str) -> str:
    """What sign-in throttling counts under: the account's id when the name is a real account's id or email (so the
    two do not give two budgets), else the name as typed. Looked up for every name, so both cost the same."""
    row = _account(db, username)  # not account_id(): that one is for the security log, and must stay optional
    return (row.id if row is not None else normalise_username(username)).lower()


def account_id(db: Session, username: str) -> str | None:
    """The id of the active account a user name names, or None. For security events only, never shown to the user."""
    row = _account(db, username)
    return row.id if row is not None else None


def _store_new_hash(db: Session, row: StaffUser, password: str) -> None:
    """Replace a hash made with older Argon2 settings or before NFKC. The length policy is not applied: an existing
    password keeps working until its owner changes it. A failure keeps the old hash and never blocks the sign-in."""
    try:
        row.password_hash = password_pepper.seal(row.id, _hasher.hash(normalise_password(password)))
        db.commit()
    except Exception:
        db.rollback()
        logging.getLogger("medibytes.auth").warning("A password hash could not be upgraded; the old one is kept")


# One key signs the session cookie (main.py) and, under its own salt, the device cookie. Unset outside
# production: a random key per process, so both end on restart.
SIGNING_KEY = settings.session_secret or secrets.token_hex(32)

# Phase 3 C: production cookies carry the browser-enforced prefixes. __Host-: accepted only with Secure, Path=/ and no
# Domain, so no other subdomain can set or replace the session cookie. __Secure-: accepted only with Secure (the device
# cookie keeps its narrow path, which __Host- does not allow). Chosen from MEDIBYTES_ENV at start-up, never from a
# request. Elsewhere (http://localhost) the plain names, which a browser needs without HTTPS. No fallback to the old
# names in production: the switch signs everyone out once, and a plain cookie someone else planted is never read.
SECURE_COOKIES = settings.medibytes_env == "production"
SESSION_COOKIE = "__Host-mb_session" if SECURE_COOKIES else "mb_session"
DEVICE_COOKIE = "__Secure-mb_device" if SECURE_COOKIES else "mb_device"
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


AUTH_METHODS = ("password", "password_totp", "password_backup_code", "password_passkey", "local_demo")


def _role_in_force(row: StaffUser | None, user_id: str) -> str | None:
    """The role a person holds now: the users row in clinical mode (the source of truth there, and fresh on every
    worker), otherwise the list in code. Never this worker's start-up copy of the users table."""
    if settings.clinical_pg_schema and row is not None:
        return row.role
    person = identity.DIRECTORY.get(user_id)
    return person.role if person else None


def start_session(db: Session, session: dict, user: identity.User, *, method: str) -> identity.User:
    """Start a session for ``user``, recording how it was signed into and the role in force now (not the role the
    caller's copy says), and return the person as they are now (role refreshed in clinical mode)."""
    if method not in AUTH_METHODS:
        raise UserFacingError(f"Unknown sign-in method {method!r}")
    end_session(db, session)  # signing in over a live session ends it, so its cookie stops working too
    row = db.get(StaffUser, user.id)
    if row is not None:
        identity.refresh_if_changed(row)
    session_id = secrets.token_urlsafe(32)  # 256 random bits
    now = _now()
    db.add(UserSession(id_hash=_id_hash(session_id), user_id=user.id, created_at=now, last_seen_at=now,
                       expires_at=now + timedelta(seconds=settings.session_max_age_seconds),
                       role=_role_in_force(row, user.id), auth_method=method))
    # Nobody is acting yet (the cookie is only set below), so the user is named here. Failed attempts are not audited.
    add_audit(db, "sign_in", "user", user.id, actor_name=user.name, actor_id=user.id, meta={"method": method})
    db.commit()
    session.clear()
    session.update(sid=session_id, tenant_id=settings.tenant_id)
    if time.monotonic() >= _next_cleanup:
        delete_ended_sessions(db)
    return identity.DIRECTORY.get(user.id) or user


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
        if user is not None:
            identity.refresh_if_changed(user)  # drops a deactivated person from this worker's directory (AZ-17)
        return None
    role = _role_in_force(user, row.user_id)
    if row.role is None:
        row.role = role  # a session from before 0015: it keeps the role in force at its first request since
        db.commit()
    elif row.role != role:
        _end_sessions_for_role_change(db, row.user_id, row.role, role)
        return None
    identity.refresh_if_changed(user)  # clinical mode: this worker's copy follows the users table
    if active and now - row.last_seen_at >= LAST_SEEN_EVERY:
        row.last_seen_at = now
        db.commit()
    return row.user_id


def _end_sessions_for_role_change(db: Session, user_id: str, granted: str, now_role: str | None) -> None:
    """A session was granted another role than the person holds now: end all of their sessions. The worker that
    ends them audits it; another worker that sees the same change finds them already ended and writes nothing."""
    ended = revoke_user_sessions(db, user_id, "role_change")
    if ended:
        add_audit(db, "sessions_revoked_role_change", "user", user_id, actor_type="system", actor_name="Session check",
                  meta={"sessions": ended, "role_granted": granted, "role_now": now_role})
    db.commit()
    if ended:
        security_events.record_account_event(security_events.SESSIONS_REVOKED_ROLE_CHANGE, account=user_id,
                                             outcome="revoked")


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


def revoke_user_sessions(db: Session, user_id: str, reason: str, keep: dict | None = None) -> int:
    """Revoke every open session of one user, except the session ``keep`` (the request's own, for a self-service
    password change or "sign out other sessions"). How many it revoked; the caller commits."""
    keep_id = keep.get("sid") if keep else None
    spare = [UserSession.id_hash != _id_hash(keep_id)] if isinstance(keep_id, str) else []
    return db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None), *spare, *_this_hospital())
        .values(revoked_at=_now(), revoked_reason=reason)
    ).rowcount


# ---------- Phase 3: one's own sessions ----------

def _handle(id_hash: bytes) -> str:
    """An opaque name for a session in the panel: neither the session id nor its stored hash leaves the server."""
    return hmac.new(SIGNING_KEY.encode(), b"session-handle\n" + id_hash, hashlib.sha256).hexdigest()[:32]


def _open_sessions(db: Session, user_id: str) -> list[UserSession]:
    """The person's sessions that still work: not revoked, not past their end, not idle past the limit."""
    now = _now()
    return db.query(UserSession).filter(
        UserSession.user_id == user_id, UserSession.revoked_at.is_(None), UserSession.expires_at > now,
        UserSession.last_seen_at >= now - timedelta(seconds=settings.session_idle_seconds), *_this_hospital(),
    ).all()


def list_own_sessions(db: Session, session: dict, user_id: str) -> list[dict]:
    """This person's open sessions, this one first: times, how it was signed into, and which one is this browser.
    No id, hash, address or browser detail."""
    current = session.get("sid")
    current_hash = _id_hash(current) if isinstance(current, str) else None
    idle = timedelta(seconds=settings.session_idle_seconds)
    rows = []
    for row in _open_sessions(db, user_id):
        rows.append({
            "handle": _handle(row.id_hash),
            "signed_in_at": row.created_at.isoformat(timespec="seconds"),
            "last_active_at": row.last_seen_at.isoformat(timespec="minutes"),
            "ends_by": min(row.expires_at, row.last_seen_at + idle).isoformat(timespec="minutes"),
            "method": row.auth_method,  # None for a session from before 0015
            "current": row.id_hash == current_hash,
        })
    rows.sort(key=lambda r: r["last_active_at"], reverse=True)  # most recently active first
    rows.sort(key=lambda r: not r["current"])  # then this browser on top (the sort is stable)
    return rows


class CurrentSession(Exception):
    """The session named is the one making the request: use sign out instead."""


def end_own_session(db: Session, session: dict, user_id: str, handle: str) -> bool:
    """End one of this person's other open sessions, named by its handle. False when no open session of theirs has
    that handle (ended already, someone else's, or made up); CurrentSession for this request's own. Audited."""
    current = session.get("sid")
    current_hash = _id_hash(current) if isinstance(current, str) else None
    match = next((row for row in _open_sessions(db, user_id) if hmac.compare_digest(_handle(row.id_hash), handle)), None)
    if match is None:
        return False
    if match.id_hash == current_hash:
        raise CurrentSession()
    ended = db.execute(
        update(UserSession)
        .where(UserSession.id_hash == match.id_hash, UserSession.user_id == user_id, UserSession.revoked_at.is_(None),
               *_this_hospital())
        .values(revoked_at=_now(), revoked_reason="signed_out_elsewhere")
    ).rowcount
    if ended:
        add_audit(db, "session_ended_by_user", "user", user_id, meta={"sessions": ended, "which": "one"})
    db.commit()
    return bool(ended)


def end_other_sessions(db: Session, session: dict, user_id: str) -> int:
    """End every open session of this person except this request's own. How many; audited when any."""
    if not isinstance(session.get("sid"), str):
        raise CurrentSession()  # without a session of its own there is nothing to keep: refuse rather than end all
    ended = revoke_user_sessions(db, user_id, "signed_out_elsewhere", keep=session)
    if ended:
        add_audit(db, "session_ended_by_user", "user", user_id, meta={"sessions": ended, "which": "others"})
    db.commit()
    return ended


# ---------- Phase 2: password checks for a signed-in person ----------

REAUTH_SECONDS = 5 * 60  # how long re-entering the password unlocks high-risk Admin actions, in this session only


def _session_row(db: Session, session: dict) -> UserSession | None:
    session_id = session.get("sid")
    if not isinstance(session_id, str) or session.get("tenant_id") != settings.tenant_id:
        return None
    return db.get(UserSession, _id_hash(session_id))


def password_is_right(db: Session, user_id: str, password: str) -> bool:
    """Whether this is the person's current password (same checks, and hash upgrade, as sign-in)."""
    row = db.get(StaffUser, user_id)
    if row is None or not row.password_hash:
        _matches(_DUMMY_HASH, password)  # same cost either way
        return False
    ok, upgrade = _check(row, password)
    if ok and upgrade:
        _store_new_hash(db, row, password)
    return ok


def mark_reauthenticated(db: Session, session: dict) -> bool:
    """Record on this session's row that its person just re-entered their password. False without a session row."""
    row = _session_row(db, session)
    if row is None:
        return False
    row.reauth_at = _now()
    db.commit()
    return True


def recently_reauthenticated(db: Session, session: dict) -> bool:
    """Whether this session's person re-entered their password in the last REAUTH_SECONDS. Kept on the server-side
    session row, so nothing the browser sends (local storage, a header, the role) can stand in for it."""
    row = _session_row(db, session)
    return (row is not None and row.revoked_at is None and row.reauth_at is not None
            and timedelta(0) <= _now() - row.reauth_at <= timedelta(seconds=REAUTH_SECONDS))


REAUTH_NEEDED = "Confirm your password to continue"
REAUTH_HEADER = "X-MediBytes-Reauth"  # "required" on the 403, so the app knows to ask for the password


def require_recent_password(request: Request) -> None:
    """Route dependency for high-risk actions: 403 unless this session's person re-entered their password in the
    last REAUTH_SECONDS (POST /api/auth/reauth). Only the test harness's X-User-Id identity, which has no session to
    bind to and exists only under MEDIBYTES_ENV=test, is let through without one."""
    if not isinstance(request.session.get("sid"), str):
        if settings.medibytes_env == "test":
            return
        raise HTTPException(403, REAUTH_NEEDED, headers={REAUTH_HEADER: "required"})
    from ..db import SessionLocal

    with SessionLocal() as db:
        fresh = recently_reauthenticated(db, request.session)
    if not fresh:
        raise HTTPException(403, REAUTH_NEEDED, headers={REAUTH_HEADER: "required"})


def require_password_for_clinical_signing(request: Request) -> None:
    """D-AZ-14: discharge signing and medicine orders need a password re-entered in the last REAUTH_SECONDS, but only
    with REAUTH_CLINICAL_SIGNING=on (off until clinical approval). Runs after the role check, never instead of it."""
    if settings.reauth_clinical_signing == "on":
        require_recent_password(request)


def change_own_password(db: Session, session: dict, user_id: str, new_password: str) -> None:
    """Self-service change (the current password is checked by the caller first): new hash under the one policy,
    every other session of the person revoked, this one kept, and the change audited without the password."""
    row = db.get(StaffUser, user_id)
    if row is None:
        raise UserFacingError("This account has no password to change")
    row.password_hash = password_pepper.seal(user_id, hash_password(new_password, user_id))
    revoke_user_sessions(db, user_id, "password_change", keep=session)
    person = identity.DIRECTORY.get(user_id)
    add_audit(db, "password_change", "user", user_id, actor_name=person.name if person else user_id, actor_id=user_id,
              meta={"how": "self_service", "other_sessions": "revoked"})
    db.commit()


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
    row.password_hash = password_pepper.seal(user_id, hash_password(password, user_id))
    revoke_user_sessions(db, user_id, "password_change")
    # Only the operator command line changes a password, so there is no acting user: the entry says so, and
    # names whose password it was. The password itself is never recorded.
    add_audit(db, "password_change", "user", user_id, actor_type="system", actor_name="Operator command line")
    db.commit()


def change_role(db: Session, user_id: str, role: str) -> tuple[str, int]:
    """Operator only (``python -m app.set_role``): give an active staff member another role. One transaction: the users
    row is locked, its role changed, every session of the person ended (role_change) and the change audited, so
    nobody keeps the old role's rights for even one more request. (previous role, sessions ended).

    Clinical mode only: there the users table is the source of roles. Otherwise roles are the list in code
    (identity.USERS) and change with a deploy; the session check ends the old sessions then."""
    if not settings.clinical_pg_schema:
        raise UserFacingError("Roles come from the list in code (identity.USERS) in this mode; change it there and "
                              "redeploy. Sessions granted the old role end at their next request")
    if role not in identity.ROLE_LABELS:
        raise UserFacingError(f"Unknown role {role!r}; use one of: {', '.join(identity.ROLE_LABELS)}")
    tenant = [StaffUser.tenant_id == settings.tenant_id] if hasattr(StaffUser, "tenant_id") else []
    row = db.query(StaffUser).filter(StaffUser.id == user_id, *tenant).with_for_update().one_or_none()
    if row is None or not row.is_active or not row.is_person:
        raise UserFacingError(f"No active staff member {user_id}")
    before = row.role
    if before == role:
        raise UserFacingError(f"{user_id} already has the role {role}")
    row.role = role
    ended = revoke_user_sessions(db, user_id, "role_change")
    add_audit(db, "role_changed", "user", user_id, actor_type="system", actor_name="Operator command line",
              before={"role": before}, after={"role": role}, meta={"sessions_revoked": ended})
    db.commit()
    identity.load_database_users()  # this process; every other worker follows at its next request for the person
    return before, ended
