"""Security events for monitoring: failed sign-ins (401), throttled sign-ins (429), a busy sign-in (503), and from
Phase 2 wrong authenticator codes, wrong reset codes, breached passwords and required MFA not yet set up.
Since authorization Phase 1, refused authorization requests too (``access_denied``, written by services/policy.py).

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
from . import identity, security_alerts

SIGN_IN_FAILED = "sign_in_failed"
SIGN_IN_THROTTLED = "sign_in_throttled"
SIGN_IN_BUSY = "sign_in_busy"
MFA_FAILED = "mfa_failed"  # a wrong or replayed authenticator or backup code after the right password
MFA_NOT_ENROLLED = "mfa_not_enrolled"  # MFA_MODE=log: someone in MFA_REQUIRED_ROLES signed in without it
RESET_CODE_FAILED = "reset_code_failed"  # a password reset code that is wrong, used or expired
BREACHED_PASSWORD = "breached_password"  # a new password found in the breached list (accepted in log mode)
ADMIN_SEPARATION_REFUSED = "admin_separation_refused"  # one Admin tried to take both recovery steps, or one that is enough alone
SESSIONS_REVOKED_ROLE_CHANGE = "sessions_revoked_role_change"  # a role in force differed from the one a session was granted
PASSKEY_COUNTER_ROLLBACK = "passkey_counter_rollback"  # a signed passkey response whose counter went back: blocked
READ_TRAIL_FAILED = "read_trail_failed"  # a patient read could not be added to patient_reads (AZ-06); the request went on
CARE_TEAM_WOULD_DENY = "care_team_would_deny"  # CARE_TEAM_MODE=log: first open of a patient outside the care team
CARE_TEAM_OBSERVE_FAILED = "care_team_observe_failed"  # log mode could not check or record a care-team observation
PASSKEY_POLICY_REFUSED = "passkey_policy_refused"  # a passkey stored in the computer itself, without an exception
ACCESS_DENIED = "access_denied"  # an authorization refusal (services/policy.py): role, patient, record, step
REAUTH_FAILED = "reauth_failed"  # a wrong password, or too many, when re-entering it while signed in
OPERATOR_BOTH_STEPS = "operator_both_steps"  # one server account did both recovery steps for a Senior/Admin in 24 h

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
        who = account() if account else None  # looked up once, here, on the request's own session
        if event in (SIGN_IN_FAILED, SIGN_IN_THROTTLED):  # counted before the once-a-minute log limit below
            security_alerts.failed_sign_in(fingerprint, who)
            if who:
                security_alerts.notify(who, "failed_sign_ins")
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
            "account": who,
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


def record_account_event(event: str, *, account: str | None, status: int | None = None, outcome: str | None = None,
                         actor: str | None = None) -> None:
    """Write one security event about an account (no typed name involved). Never raises, never takes a secret:
    callers pass the account id, the acting staff member's id when someone else acted on it, and a fixed outcome
    word only."""
    try:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event,
            "tenant": settings.tenant_id,
            "account": account,
            "request_id": identity.audit_context().get("request_id"),
        }
        if status is not None:
            entry["status"] = status
        if outcome is not None:
            entry["outcome"] = outcome
        if actor is not None:
            entry["actor"] = actor
        log.info(json.dumps(entry, separators=(",", ":")))
        if event == MFA_FAILED:
            security_alerts.mfa_failed(account)
            if account and status == 401:  # at sign-in: the password was right (a 400 is a code check while signed in)
                security_alerts.notify(account, "failed_second_step")
        elif event == PASSKEY_COUNTER_ROLLBACK:
            security_alerts.passkey_counter_rollback(account)
        elif event == READ_TRAIL_FAILED:
            security_alerts.read_trail_failed(outcome or "not_recorded")
    except Exception:  # logging must never decide a sign-in
        pass


def record_operator_both_steps(*, account: str, action: str, os_account: str, operator: str, reason: str) -> None:
    """One server account issued a Senior Doctor or Admin a reset code and reset their authenticator within 24 hours
    (allowed, D-AZ-06, but it is a full takeover path, so it is logged for review). Never raises. The operator's stated
    name and reason are the ones the operator typed, also in the audit entry; never a code or a password."""
    try:
        log.info(json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": OPERATOR_BOTH_STEPS,
            "tenant": settings.tenant_id,
            "account": account,
            "action": action,
            "os_account": os_account,
            "operator": operator,
            "reason": reason,
        }, separators=(",", ":")))
    except Exception:  # logging must never decide a recovery
        pass


def record_access_denied(*, rule: str, action: str | None, status: int, account: str | None, role: str | None,
                         route: str | None) -> None:
    """Write one authorization refusal (services/policy.py). Never raises. Fixed words and ids only: no message,
    name, patient id or request path (the route is its template). Repeats of one account, rule, action and route
    are written once a minute at most, with the count left out."""
    try:
        repeats = _repeats_to_report(ACCESS_DENIED, f"{account}|{rule}|{action}|{route}")
        if repeats is None:
            return
        request = identity.audit_context()
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": ACCESS_DENIED,
            "status": status,
            "tenant": settings.tenant_id,
            "account": account,
            "role": role,
            "action": action,
            "rule": rule,
            "method": request.get("request_method"),
            "route": route,
            "request_id": request.get("request_id"),
        }
        if repeats:
            entry["repeats_not_logged"] = repeats
        log.info(json.dumps(entry, separators=(",", ":")))
    except Exception:  # logging must never decide a request
        pass


def reset() -> None:
    """Forget which events were written (tests)."""
    with _lock:
        _last_written.clear()
