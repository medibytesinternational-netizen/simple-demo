"""Security events for monitoring: failed sign-ins (401), throttled sign-ins (429) and a busy sign-in (503).

Not the audit trail. Phase 5 decided the tamper-evident audit chain records successful sign-in, sign-out and
password change only, and it is the clinical record of who did what. These events go to the application log
instead, one JSON object per line on the ``medibytes.security`` logger (standard error), where the hosting
platform's log collector keeps them. Retention is therefore the platform's log retention, not the audit policy.

Never written: the password, the user name as typed, cookies, session ids, tokens or any patient data. The typed
name is replaced by a keyed fingerprint (HMAC-SHA256 with the session signing key, 12 hex characters), so repeated
guesses at one name can be tracked without storing what was typed (people sometimes type a password into the name
field). A failed sign-in for a real account also names that account's id.

A throttled or busy answer for the same name is written once a minute at most, with a count of the repeats left
out, so a flood of refused requests cannot flood the log. Writing an event can never change the answer: any error
here is swallowed and the request is refused exactly as before.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone

from ..config import settings
from . import identity

SIGN_IN_FAILED = "sign_in_failed"
SIGN_IN_THROTTLED = "sign_in_throttled"
SIGN_IN_BUSY = "sign_in_busy"

REPEAT_WINDOW_SECONDS = 60  # a throttled or busy event for one name is written at most this often
MAX_TRACKED = 10_000  # names remembered for that, oldest dropped first, so memory stays bounded

log = logging.getLogger("medibytes.security")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False  # written once, by this handler, never echoed by the root logger

_now = time.monotonic  # replaced in tests
_lock = threading.Lock()
_last_written: OrderedDict[tuple[str, str], list] = OrderedDict()  # (event, fingerprint) -> [time written, repeats]


def name_fingerprint(normalised_name: str) -> str:
    from .auth import SIGNING_KEY  # imported here: auth is the module that owns the key

    digest = hmac.new(SIGNING_KEY.encode(), b"medibytes.security-event:" + normalised_name.encode(), hashlib.sha256)
    return digest.hexdigest()[:12]


def _repeats_to_report(event: str, fingerprint: str) -> int | None:
    """None to skip this event (one like it was written under a minute ago); else how many were skipped before it."""
    key, now = (event, fingerprint), _now()
    with _lock:
        seen = _last_written.get(key)
        if seen is not None and now - seen[0] < REPEAT_WINDOW_SECONDS:
            seen[1] += 1
            return None
        repeats = seen[1] if seen is not None else 0
        _last_written.pop(key, None)
        _last_written[key] = [now, 0]
        while len(_last_written) > MAX_TRACKED:
            _last_written.popitem(last=False)
    return repeats


def record(event: str, normalised_name: str, status: int, *, trusted_device: bool,
           account: Callable[[], str | None] | None = None, retry_after: int | None = None) -> None:
    """Write one sign-in security event. Never raises. ``account`` looks up the named account's id; it runs in here,
    so a failing lookup is swallowed with the rest."""
    try:
        fingerprint = name_fingerprint(normalised_name)
        repeats = 0
        if event != SIGN_IN_FAILED:
            repeats = _repeats_to_report(event, fingerprint)
            if repeats is None:
                return
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event,
            "status": status,
            "tenant": settings.tenant_id,
            "name_fp": fingerprint,
            "account": account() if account else None,
            "trusted_device": trusted_device,
            "request_id": identity.audit_context().get("request_id"),
        }
        if retry_after is not None:
            entry["retry_after"] = retry_after
        if repeats:
            entry["repeats_not_logged"] = repeats
        log.info(json.dumps(entry, separators=(",", ":")))
    except Exception:  # logging must never decide a sign-in
        pass


def reset() -> None:
    """Forget which events were written (tests)."""
    with _lock:
        _last_written.clear()
