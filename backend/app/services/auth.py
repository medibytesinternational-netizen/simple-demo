"""SEC-01: passwords, server-side sessions and the session cookie.

Passwords are hashed with scrypt (standard library). A session token is random; the database keeps only
its SHA-256, so a copy of the database cannot be replayed as a cookie. A session ends 8 hours after sign-in
or after 30 minutes without a request, whichever comes first. There is no account lockout (it would let
anyone lock a clinician out); instead failed sign-ins are throttled (SEC-13, ``LoginThrottle``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections import deque
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import clock
from ..config import settings
from ..models import UserAccount, UserSession
from .identity import USERS, User

COOKIE = "mb_session"
SESSION_LIFETIME = timedelta(hours=8)
IDLE_TIMEOUT = timedelta(minutes=30)
TOUCH_EVERY = timedelta(minutes=1)
MIN_PASSWORD = 12
MAX_PASSWORD = 256  # scrypt cost is per byte of input too; a cap keeps one request cheap
ROLES = ("doctor", "senior_doctor", "junior_doctor", "nurse")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
log = logging.getLogger("medibytes.auth")


def hash_password(password: str) -> str:
    check_password_rules(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), digest=base64.b64encode(digest).decode()
    )


def check_password_rules(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"A password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters")


# Checked when the username is unknown, so a wrong username takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(24))


def verify_password(password: str, stored: str | None) -> bool:
    if len(password) > MAX_PASSWORD:
        return False
    try:
        scheme, n, r, p, salt, digest = (stored or _DUMMY_HASH).split("$")
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, base64.b64decode(digest)) and stored is not None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def as_user(account: UserAccount) -> User:
    home = next((u.home for u in USERS if u.role == account.role), "/tasks")
    return User(account.id, account.display_name, account.role, home)


def authenticate(db: Session, username: str, password: str) -> UserAccount | None:
    account = db.scalar(select(UserAccount).where(UserAccount.username == username.strip().lower()))
    ok = verify_password(password, account.password_hash if account else None)
    if not ok or account is None or account.disabled:
        return None
    return account


def start_session(db: Session, account: UserAccount, token: str | None = None) -> str:
    """A new session for ``account``; returns the cookie token. ``token`` is for test fixtures only."""
    token = token or secrets.token_urlsafe(32)
    now = clock.real_utcnow()
    # Expired sessions are cleared here rather than by a job.
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))
    db.add(UserSession(token_hash=_token_hash(token), user_id=account.id, created_at=now,
                       expires_at=now + SESSION_LIFETIME, last_seen_at=now))
    db.commit()
    return token


def session_user(db: Session, token: str | None) -> User | None:
    """The signed-in user for a cookie token, or None (unknown, expired, idle too long, or disabled)."""
    if not token or len(token) > 128:
        return None
    row = db.get(UserSession, _token_hash(token))
    if row is None:
        return None
    now = clock.real_utcnow()
    account = db.get(UserAccount, row.user_id)
    if now >= row.expires_at or now - row.last_seen_at >= IDLE_TIMEOUT or account is None or account.disabled:
        db.delete(row)
        db.commit()
        return None
    if now - row.last_seen_at >= TOUCH_EVERY:
        row.last_seen_at = now
        db.commit()
    return as_user(account)


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == _token_hash(token)))
        db.commit()


def end_all_sessions(db: Session, user_id: str) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))


class LoginThrottle:
    """SEC-13: failed sign-ins per (client address, username) and per client address, in a sliding window.

    Over a limit, sign-in answers 429 until the oldest failure in the window expires: a pause, never a
    permanent lock, and the same answer whether or not the account exists. There is deliberately no
    per-username limit across addresses, which would let anyone pause a named clinician's sign-in.
    G3: the per-address cap does not pause a username that signed in successfully from that address in the
    last TRUST_FOR, so one person failing many sign-ins behind a shared hospital address cannot lock out
    staff who already work from there. The per-username-and-address limit still applies to everyone, and an
    unknown username never succeeds, so it never earns the exemption. Failures against trusted usernames
    from one address share their own cap, PER_ADDRESS_TRUSTED, so the exemption cannot be used to try a
    few guesses on each of many staff accounts.
    shortcut: kept in process memory, so it is per worker and reset by a restart; move it to a shared
    store (database or cache) before running more than one worker.
    """

    WINDOW = 15 * 60
    PER_USER_AND_ADDRESS = 5
    PER_ADDRESS = 50
    PER_ADDRESS_TRUSTED = 50
    TRUST_FOR = 7 * 24 * 60 * 60
    MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._failures: dict[tuple, deque] = {}
        self._trusted: dict[tuple, float] = {}  # (address, username) -> last successful sign-in
        self._lock = threading.Lock()

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    def _keys(self, address: str, username: str) -> list[tuple[tuple, int]]:
        return [(("pair", address, username.strip().lower()), self.PER_USER_AND_ADDRESS),
                (("address", address), self.PER_ADDRESS)]

    def _recent(self, key: tuple, now: float) -> deque:
        times = self._failures.get(key, deque())
        while times and now - times[0] >= self.WINDOW:
            times.popleft()
        return times

    def _is_trusted(self, address: str, username: str, now: float) -> bool:
        last = self._trusted.get((address, username.strip().lower()))
        return last is not None and now - last < self.TRUST_FOR

    def retry_after(self, address: str, username: str) -> int:
        """Seconds until a sign-in may be tried again; 0 when it may be tried now."""
        now = self._now()
        with self._lock:
            keys = self._keys(address, username)
            if self._is_trusted(address, username, now):  # trusted names share their own address cap
                keys = [keys[0], (("trusted_address", address), self.PER_ADDRESS_TRUSTED)]
            waits = [self.WINDOW - (now - times[0]) for key, limit in keys
                     if len(times := self._recent(key, now)) >= limit]
        return max(1, int(max(waits)) + 1) if waits else 0

    def failed(self, address: str, username: str) -> None:
        now = self._now()
        with self._lock:
            if len(self._failures) > self.MAX_KEYS:  # bound memory: drop keys with nothing recent
                self._failures = {k: v for k, v in self._failures.items() if self._recent(k, now)}
            if len(self._trusted) > self.MAX_KEYS:
                self._trusted = {k: t for k, t in self._trusted.items() if now - t < self.TRUST_FOR}
            for key, _limit in self._keys(address, username):
                self._failures.setdefault(key, self._recent(key, now)).append(now)
            if self._is_trusted(address, username, now):
                key = ("trusted_address", address)
                times = self._failures.setdefault(key, self._recent(key, now))
                times.append(now)
                if len(times) == self.PER_ADDRESS_TRUSTED:
                    log.warning("Sign-in failures for trusted usernames from %s reached %d in 15 minutes; "
                                "further attempts from this address are paused", address, self.PER_ADDRESS_TRUSTED)

    def succeeded(self, address: str, username: str) -> None:
        with self._lock:
            self._failures.pop(self._keys(address, username)[0][0], None)
            self._trusted[(address, username.strip().lower())] = self._now()

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._trusted.clear()


LOGIN_THROTTLE = LoginThrottle()


def cookie_options() -> dict:
    return {
        "key": COOKIE, "httponly": True, "samesite": "lax", "path": "/api",
        "secure": settings.production, "max_age": int(SESSION_LIFETIME.total_seconds()),
    }


def seed_demo_accounts(db: Session) -> None:
    """The four demo staff as accounts with no password (demo sign-in only). Never in production;
    an existing account is left as it is."""
    if not settings.demo_login:
        return
    now = clock.real_utcnow()
    for user in USERS:
        if db.get(UserAccount, user.id) is None:
            db.add(UserAccount(id=user.id, username=user.id, display_name=user.name, role=user.role,
                               password_hash=None, disabled=False, created_at=now, updated_at=now))
    db.commit()
