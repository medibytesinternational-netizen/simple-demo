"""Sign-in throttling, after OWASP's "device cookie" protocol: lockouts that an attacker cannot turn
against staff, and a cap on password checks running at once.

Three counters, each with a progressive cooldown (it doubles with every further failure, up to 15 minutes; locks
are always temporary). Failures are forgotten only after 15 quiet minutes counted from the last failure AND from the
end of any lock, so the count keeps climbing across cooldowns instead of starting again the moment the longest one
ends (ASVS 6.3.1: an attacker gets one guess per 15 minutes once at the cap, not a fresh run of guesses):

* untrusted, per user name: attempts from browsers with no device cookie for that account (unknown
  names are counted the same way, so a cooldown never tells whether an account exists).
* per device: attempts from one browser holding a valid device cookie for the account, issued after an
  earlier successful sign-in there (services/auth.py). While the account's untrusted counter is cooling
  down, that browser can still sign in, within its own limit.
* signed in, per account: the password a signed-in person re-enters for a sensitive action (start_signed_in), and,
  counted apart, their second factor (start_signed_in_code), so knowing the password never buys more code guesses.
  Kept apart from the sign-in counter, so wrong passwords typed at the sign-in screen by anyone cannot block the
  real person's re-authentication, password change or Admin recovery actions; it needs a session to touch.
* reset code, per typed name: attempts to use a reset code (start_reset). Kept apart from sign-in for the same reason:
  wrong sign-ins by anyone must not stop the person from using the code an Admin handed them.

So someone hammering a predictable staff id locks out only browsers that never signed in as that person,
never the staff member's own browser. There is deliberately no per-address counter: behind Railway's
proxy every request shares one address, and a hospital's staff share one public address anyway, so an
address-wide lock would be a hospital-wide lock.

An attempt is counted when it starts, before the password is checked, and the count is cleared only
if it succeeds; so attempts sent at the same moment cannot slip past the limit. A wrong authenticator code after
the right password is counted the same way (routes/auth.py).

The counters live in the login_throttle table, so every worker shares them and they survive a restart. Each
failure is one conditional UPDATE that only succeeds while the key is not locked, so two workers cannot both slip
past the limit. The key is a keyed hash (HMAC with SESSION_SECRET) of the name or device nonce: what was typed is
never stored. Every worker must therefore share one SESSION_SECRET, which production already requires; changing it
starts the counts afresh. Rows are never deleted by the app (the production login has no DELETE): junk names add
small inert rows. Only the cap on password checks running at once (hash_slot) stays per process, since it
protects that process's CPU.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import and_, case, delete, select, update

from ..config import settings
from ..db import SessionLocal
from ..models import LoginThrottle

WINDOW_SECONDS = 15 * 60
MAX_COOLDOWN_SECONDS = 15 * 60
HASH_WAIT_SECONDS = 5
TRUSTED_HASH_SLOTS = 2  # password checks kept for browsers with a device cookie, so a flood cannot crowd them out
ACCOUNT, DEVICE = "account", "device"
# Signed-in checks: their own namespace in the keyed hash, stored under the account kind so the table and its CHECK
# need no change. No typed sign-in name can reach this hash: the namespace is a separate field of the hashed text.
SIGNED_IN = "signed_in"
SIGNED_IN_CODE = "signed_in_code"  # apart from the password, so a right password never clears wrong codes
RESET = "reset"  # reset-code attempts: the same arrangement, their own namespace

_now = time.time  # wall-clock seconds, the same in every worker; replaced in tests


class Throttled(Exception):
    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.retry_after = retry_after


class Busy(Exception):
    """Too many password checks are already running."""


def _limit(kind: str) -> int:
    return settings.login_max_failures_per_device if kind == DEVICE else settings.login_max_failures_per_account


def _cooldown(failures: int, kind: str) -> float:
    return min(settings.login_cooldown_seconds * 2 ** (failures - _limit(kind)), MAX_COOLDOWN_SECONDS)


def _key_hash(kind: str, key: str) -> bytes:
    from .auth import SIGNING_KEY  # imported here: auth owns the key

    return hmac.new(SIGNING_KEY.encode(), f"medibytes.login-throttle\n{kind}\n{key}".encode(), hashlib.sha256).digest()


def _this_key(kind: str, key_hash: bytes) -> list:
    where = [LoginThrottle.kind == kind, LoginThrottle.key_hash == key_hash]
    if hasattr(LoginThrottle, "tenant_id"):  # PostgreSQL; stated explicitly, so it holds even where RLS is bypassed
        where.append(LoginThrottle.tenant_id == settings.tenant_id)
    return where


def _ensure_row(db, kind: str, key_hash: bytes) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    db.execute(insert(LoginThrottle).values(kind=kind, key_hash=key_hash, failures=0, last_failure=0.0, locked_until=0.0)
               .on_conflict_do_nothing())


def _locked_until(db, kind: str, key_hash: bytes) -> float:
    return db.scalar(select(LoginThrottle.locked_until).where(*_this_key(kind, key_hash))) or 0.0


@dataclass(frozen=True)
class Attempt:
    """One sign-in attempt, already counted as a failure until ``succeeded`` clears it."""

    kind: str
    key_hash: bytes

    @property
    def trusted(self) -> bool:
        return self.kind == DEVICE


def _attempt(name: str, device_nonce: str | None) -> Attempt:
    return Attempt(DEVICE, _key_hash(DEVICE, device_nonce)) if device_nonce else Attempt(ACCOUNT, _key_hash(ACCOUNT, name))


def check(name: str, device_nonce: str | None) -> None:
    """Raise Throttled while this user name (or trusted browser) cools down, without counting anything:
    a refused request then costs no password-check slot."""
    attempt = _attempt(name, device_nonce)
    with SessionLocal() as db:
        wait = _locked_until(db, attempt.kind, attempt.key_hash) - _now()
    if wait > 0:
        raise Throttled(int(wait) + 1)


def start(name: str, device_nonce: str | None) -> Attempt:
    """Count an attempt for this user name (or this trusted browser), or raise Throttled while it cools down."""
    return _count(_attempt(name, device_nonce))


def start_signed_in(user_id: str) -> Attempt:
    """Count a signed-in person's re-entered password (their own counter), or raise Throttled."""
    return _count(Attempt(ACCOUNT, _key_hash(SIGNED_IN, user_id)))


def start_signed_in_code(user_id: str) -> Attempt:
    """Count a signed-in person's code or passkey check (its own counter), or raise Throttled."""
    return _count(Attempt(ACCOUNT, _key_hash(SIGNED_IN_CODE, user_id)))


def start_reset(name: str) -> Attempt:
    """Count an attempt to use a reset code for this typed name (its own counter), or raise Throttled."""
    return _count(Attempt(ACCOUNT, _key_hash(RESET, name)))


def recent_failures(name: str) -> int:
    """Attempts counted for this user name from browsers not remembered for it, in the current run (the same 15-minute
    rule as _count), or 0. Read only. Includes an attempt still in progress from such a browser (ASVS 6.3.5)."""
    key_hash, now = _key_hash(ACCOUNT, name), _now()
    with SessionLocal() as db:
        row = db.execute(select(LoginThrottle.failures, LoginThrottle.last_failure, LoginThrottle.locked_until)
                         .where(*_this_key(ACCOUNT, key_hash))).first()
    if row is None or (row.last_failure < now - WINDOW_SECONDS and row.locked_until < now - WINDOW_SECONDS):
        return 0
    return row.failures


def _count(attempt: Attempt) -> Attempt:
    kind, key_hash = attempt.kind, attempt.key_hash
    now = _now()
    with SessionLocal() as db:
        _ensure_row(db, kind, key_hash)
        # One statement: counted only while not locked, so racing attempts each get their own count.
        failures = db.execute(
            update(LoginThrottle)
            .where(*_this_key(kind, key_hash), LoginThrottle.locked_until <= now)
            .values(failures=case((and_(LoginThrottle.last_failure < now - WINDOW_SECONDS,
                                        LoginThrottle.locked_until < now - WINDOW_SECONDS), 1),
                                  else_=LoginThrottle.failures + 1),
                    last_failure=now)
            .returning(LoginThrottle.failures)
        ).scalar_one_or_none()
        if failures is None:  # cooling down: nothing counted
            wait = _locked_until(db, kind, key_hash) - now
            db.commit()
            raise Throttled(int(max(wait, 0)) + 1)
        if failures >= _limit(kind):
            until = now + _cooldown(failures, kind)
            db.execute(update(LoginThrottle).where(*_this_key(kind, key_hash), LoginThrottle.locked_until < until)
                       .values(locked_until=until))
        db.commit()
    return attempt


def succeeded(attempt: Attempt) -> None:
    """The password was right: forget this key's failures. A trusted browser's success leaves the
    untrusted counter alone, so an attacker's cooldown is not lifted by the real user signing in."""
    with SessionLocal() as db:
        db.execute(update(LoginThrottle).where(*_this_key(attempt.kind, attempt.key_hash))
                   .values(failures=0, last_failure=0.0, locked_until=0.0))
        db.commit()


_untrusted_slots = threading.BoundedSemaphore(settings.login_max_concurrent_hashes)
_trusted_slots = threading.BoundedSemaphore(TRUSTED_HASH_SLOTS)


@contextmanager
def hash_slot(trusted: bool):
    """Hold one of the password-check slots; Busy if none frees up in a few seconds. Browsers with a
    device cookie have their own slots, so a flood from unknown browsers cannot keep staff out."""
    slots = _trusted_slots if trusted else _untrusted_slots
    if not slots.acquire(timeout=HASH_WAIT_SECONDS):
        raise Busy()
    try:
        yield
    finally:
        slots.release()


STALE_SECONDS = 24 * 60 * 60  # quiet for a day: far past the counting window, so the row's count is already void


def delete_stale(db) -> int:
    """Delete counters with no failure and no lock in the last day (junk names leave one each). Needs DELETE, so
    only `python -m app.purge_ended_sessions` (owner login) calls it; the caller commits."""
    cutoff = _now() - STALE_SECONDS
    where = [LoginThrottle.last_failure < cutoff, LoginThrottle.locked_until < cutoff]
    if hasattr(LoginThrottle, "tenant_id"):
        where.append(LoginThrottle.tenant_id == settings.tenant_id)
    return db.execute(delete(LoginThrottle).where(*where)).rowcount


def reset() -> None:
    """Forget every count (tests)."""
    with SessionLocal() as db:
        db.execute(delete(LoginThrottle))
        db.commit()
