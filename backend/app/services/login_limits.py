"""Sign-in throttling, after OWASP's "device cookie" protocol: lockouts that an attacker cannot turn
against staff, and a cap on password checks running at once.

Two kinds of counter, each with a progressive cooldown (it doubles with every further failure, up to
15 minutes; a failure older than 15 minutes is forgotten; locks are always temporary):

* untrusted, per user name: attempts from browsers with no device cookie for that account (unknown
  names are counted the same way, so a cooldown never tells whether an account exists).
* per device: attempts from one browser holding a valid device cookie for the account, issued after an
  earlier successful sign-in there (services/auth.py). While the account's untrusted counter is cooling
  down, that browser can still sign in, within its own limit.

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

from sqlalchemy import case, delete, select, update

from ..config import settings
from ..db import SessionLocal
from ..models import LoginThrottle

WINDOW_SECONDS = 15 * 60
MAX_COOLDOWN_SECONDS = 15 * 60
HASH_WAIT_SECONDS = 5
TRUSTED_HASH_SLOTS = 2  # password checks kept for browsers with a device cookie, so a flood cannot crowd them out
ACCOUNT, DEVICE = "account", "device"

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
    attempt = _attempt(name, device_nonce)
    kind, key_hash = attempt.kind, attempt.key_hash
    now = _now()
    with SessionLocal() as db:
        _ensure_row(db, kind, key_hash)
        # One statement: counted only while not locked, so racing attempts each get their own count.
        failures = db.execute(
            update(LoginThrottle)
            .where(*_this_key(kind, key_hash), LoginThrottle.locked_until <= now)
            .values(failures=case((LoginThrottle.last_failure < now - WINDOW_SECONDS, 1), else_=LoginThrottle.failures + 1),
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


def reset() -> None:
    """Forget every count (tests)."""
    with SessionLocal() as db:
        db.execute(delete(LoginThrottle))
        db.commit()
