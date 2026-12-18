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
if it succeeds; so attempts sent at the same moment cannot slip past the limit.

When a table is full, the oldest entry that is not locked is dropped first, so flooding junk user names cannot
remove a lock that is in force.

shortcut: counts live in this process and reset on restart; fine for the single worker the Dockerfile
runs. Move them to a shared table or store before running more than one worker.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from ..config import settings

WINDOW_SECONDS = 15 * 60
MAX_COOLDOWN_SECONDS = 15 * 60
HASH_WAIT_SECONDS = 5
MAX_TRACKED = 10_000  # per kind; the oldest entries are dropped first, so memory stays bounded
TRUSTED_HASH_SLOTS = 2  # password checks kept for browsers with a device cookie, so a flood cannot crowd them out

_now = time.monotonic  # replaced in tests


class Throttled(Exception):
    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.retry_after = retry_after


class Busy(Exception):
    """Too many password checks are already running."""


@dataclass
class _Entry:
    failures: int = 0
    last_failure: float = 0.0
    locked_until: float = 0.0


class _Counter:
    def __init__(self, limit: Callable[[], int]):
        self._limit = limit
        self._entries: OrderedDict[str, _Entry] = OrderedDict()

    def retry_after(self, key: str, now: float) -> float:
        entry = self._entries.get(key)
        return max(0.0, entry.locked_until - now) if entry else 0.0

    def fail(self, key: str, now: float) -> None:
        entry = self._entries.pop(key, None) or _Entry()
        if now - entry.last_failure > WINDOW_SECONDS:
            entry.failures = 0
        entry.failures += 1
        entry.last_failure = now
        over = entry.failures - self._limit()
        if over >= 0:
            entry.locked_until = now + min(settings.login_cooldown_seconds * 2 ** over, MAX_COOLDOWN_SECONDS)
        self._entries[key] = entry
        while len(self._entries) > MAX_TRACKED:
            # Junk names must not push out a lock in force (AUD-20): drop the oldest entry that is not locked.
            # If every other entry is locked, drop the oldest lock, so the table stays bounded.
            victim = next((k for k, e in self._entries.items() if k != key and e.locked_until <= now), None)
            self._entries.pop(victim if victim is not None else next(iter(self._entries)))

    def clear(self, key: str) -> None:
        self._entries.pop(key, None)


_lock = threading.Lock()
_untrusted = _Counter(lambda: settings.login_max_failures_per_account)
_devices = _Counter(lambda: settings.login_max_failures_per_device)
_untrusted_slots = threading.BoundedSemaphore(settings.login_max_concurrent_hashes)
_trusted_slots = threading.BoundedSemaphore(TRUSTED_HASH_SLOTS)


@dataclass(frozen=True)
class Attempt:
    """One sign-in attempt, already counted as a failure until ``succeeded`` clears it."""

    counter: _Counter
    key: str

    @property
    def trusted(self) -> bool:
        return self.counter is _devices


def _attempt(name: str, device_nonce: str | None) -> Attempt:
    return Attempt(_devices, device_nonce) if device_nonce else Attempt(_untrusted, name)


def check(name: str, device_nonce: str | None) -> None:
    """Raise Throttled while this user name (or trusted browser) cools down, without counting anything:
    a refused request then costs no password-check slot."""
    attempt = _attempt(name, device_nonce)
    with _lock:
        wait = attempt.counter.retry_after(attempt.key, _now())
    if wait > 0:
        raise Throttled(int(wait) + 1)


def start(name: str, device_nonce: str | None) -> Attempt:
    """Count an attempt for this user name (or this trusted browser), or raise Throttled while it cools down."""
    attempt = _attempt(name, device_nonce)
    with _lock:
        now = _now()
        wait = attempt.counter.retry_after(attempt.key, now)
        if wait <= 0:
            attempt.counter.fail(attempt.key, now)
    if wait > 0:
        raise Throttled(int(wait) + 1)
    return attempt


def succeeded(attempt: Attempt) -> None:
    """The password was right: forget this key's failures. A trusted browser's success leaves the
    untrusted counter alone, so an attacker's cooldown is not lifted by the real user signing in."""
    with _lock:
        attempt.counter.clear(attempt.key)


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
    with _lock:
        _untrusted._entries.clear()
        _devices._entries.clear()
