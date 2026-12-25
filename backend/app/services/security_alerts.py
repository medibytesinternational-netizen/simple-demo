"""Suspicious-login detection, log only (Phase 4, task 1). Watches the security events and writes an ``alert`` event
on the same ``medibytes.security`` logger when a pattern crosses a threshold:

* account_failures: one typed name failed (wrong password, or refused while throttled) N times in a window;
* password_spraying: failed sign-ins for M different names within a window;
* mfa_failures: one account gave a wrong authenticator code, backup code or passkey N times in a window;
* passkey_counter_rollback: always, once per event (the passkey is already blocked for review).

It never blocks a sign-in, locks an account or notifies anyone outside the log: a SIEM or the platform's log
collector picks the alerts up from standard error. Thresholds come from settings (SECURITY_ALERT_*); the defaults
are provisional, pending the lead's approval; 0 turns a rule off.

The counters live in the security_alert_counters table, so every worker shares them. Each count is one conditional
UPDATE, and an alert is claimed with a conditional UPDATE on its last_alert_at, so two workers never both write the
same alert: after an alert, that rule stays quiet for that name (or hospital-wide, for spraying) until its window
has passed. Only INSERT, UPDATE and SELECT are used, which the restricted production login has (no DELETE).

Detection runs on one background thread per process, fed by a bounded queue: a sign-in only queues its event, so
it never waits for or holds an extra database connection (under a burst of sign-ins the request path would otherwise
use up the connection pool). The time is taken when the event is queued.

Never stored or written: the typed name (only its keyed fingerprint from security_events), passwords, codes,
cookies or tokens. Any error here is swallowed: detection can never change a sign-in.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import case, delete, func, select, update

from ..config import settings
from ..db import SessionLocal
from ..models import SecurityAlertCounter

SIGN_IN_FAILED, MFA_FAILED, SPRAYING = "sign_in_failed", "mfa_failed", "password_spraying"
HOSPITAL_WIDE = "*"

QUEUE_SIZE = 10_000

_now = time.time  # wall-clock seconds, the same in every worker; replaced in tests
_queue: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None


def _run() -> None:
    while True:
        job, args = _queue.get()
        try:
            job(*args)
        except Exception:  # detection must never stop
            pass
        finally:
            _queue.task_done()


def _submit(job, *args) -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name="security-alerts", daemon=True)
            _worker.start()
    try:
        _queue.put_nowait((job, args))
    except queue.Full:
        pass  # shortcut: a flood beyond QUEUE_SIZE pending events drops the rest uncounted; add a dropped-count event if seen


def flush() -> None:
    """Wait until every queued event has been checked (tests, and an orderly shutdown)."""
    _queue.join()


def _key(rule: str, subject: str) -> list:
    where = [SecurityAlertCounter.rule == rule, SecurityAlertCounter.subject == subject]
    if hasattr(SecurityAlertCounter, "tenant_id"):  # PostgreSQL; stated explicitly, as in login_limits
        where.append(SecurityAlertCounter.tenant_id == settings.tenant_id)
    return where


def _ensure_row(db, rule: str, subject: str) -> None:
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    db.execute(insert(SecurityAlertCounter).values(rule=rule, subject=subject, window_start=0.0, failures=0,
                                                   last_at=0.0, last_alert_at=0.0).on_conflict_do_nothing())


def _count(db, rule: str, subject: str, window: int, now: float) -> int:
    """One more failure for this rule and subject; returns the failures in the current window (it restarts once the
    first failure in it is older than ``window``)."""
    _ensure_row(db, rule, subject)
    stale = SecurityAlertCounter.window_start < now - window
    return db.execute(
        update(SecurityAlertCounter).where(*_key(rule, subject))
        .values(failures=case((stale, 1), else_=SecurityAlertCounter.failures + 1),
                window_start=case((stale, now), else_=SecurityAlertCounter.window_start), last_at=now)
        .returning(SecurityAlertCounter.failures)
    ).scalar_one()


def _claim(db, rule: str, subject: str, quiet: int, now: float) -> bool:
    """True for exactly one caller per quiet period: that caller writes the alert."""
    _ensure_row(db, rule, subject)
    return db.execute(update(SecurityAlertCounter)
                      .where(*_key(rule, subject), SecurityAlertCounter.last_alert_at <= now - quiet)
                      .values(last_alert_at=now)).rowcount == 1


def _request_id() -> str | None:
    from . import identity

    return identity.audit_context().get("request_id")


def _write(rule: str, severity: str, request_id: str | None = None, **fields) -> None:
    """One alert line; request_id: the request whose event crossed the threshold."""
    from .security_events import log

    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": "alert", "rule": rule,
             "severity": severity, "tenant": settings.tenant_id, "mode": "log_only", "request_id": request_id}
    entry.update({k: v for k, v in fields.items() if v is not None})
    log.info(json.dumps(entry, separators=(",", ":")))


def failed_sign_in(name_fp: str, account: str | None = None) -> None:
    """A sign-in for this name fingerprint failed or was refused while throttled (account: its id, when known)."""
    _submit(_failed_sign_in, name_fp, account, _now(), _request_id())


STALE_SECONDS = 24 * 60 * 60  # quiet for a day: longer than every alert window, so the row no longer counts


def delete_stale(db) -> int:
    """Delete counters with no failure and no alert in the last day (junk names leave one each). Needs DELETE, so
    only `python -m app.purge_ended_sessions` (owner login) calls it; the caller commits."""
    cutoff = _now() - STALE_SECONDS
    where = [SecurityAlertCounter.last_at < cutoff, SecurityAlertCounter.last_alert_at < cutoff]
    if hasattr(SecurityAlertCounter, "tenant_id"):
        where.append(SecurityAlertCounter.tenant_id == settings.tenant_id)
    return db.execute(delete(SecurityAlertCounter).where(*where)).rowcount


def notify(account: str, kind: str) -> None:
    """Queue an in-app notice to the account's owner (user_notices, ASVS 6.3.5): written on this thread, never in the
    sign-in's request."""
    from . import user_notices

    if user_notices.enabled():
        _submit(user_notices.suspicious, account, kind)


def mfa_failed(account: str | None) -> None:
    _submit(_mfa_failed, account, _now(), _request_id())


def _failed_sign_in(name_fp: str, account: str | None, now: float, request_id: str | None = None) -> None:
    per_name, per_name_window = settings.alert_account_failures, settings.alert_account_window_seconds
    spray, spray_window = settings.alert_spray_names, settings.alert_spray_window_seconds
    if not per_name and not spray:
        return
    try:
        alerts = []
        with SessionLocal() as db:
            failures = _count(db, SIGN_IN_FAILED, name_fp, per_name_window, now)  # spraying reads last_at
            if per_name and failures >= per_name and _claim(db, "account_failures", name_fp, per_name_window, now):
                alerts.append(("account_failures", "high", {"name_fp": name_fp, "account": account, "count": failures,
                                                            "threshold": per_name, "window_seconds": per_name_window}))
            if spray:
                names = db.execute(select(func.count()).select_from(SecurityAlertCounter).where(
                    SecurityAlertCounter.rule == SIGN_IN_FAILED, SecurityAlertCounter.last_at > now - spray_window,
                    *([SecurityAlertCounter.tenant_id == settings.tenant_id]
                      if hasattr(SecurityAlertCounter, "tenant_id") else []))).scalar_one()
                if names >= spray and _claim(db, SPRAYING, HOSPITAL_WIDE, spray_window, now):
                    alerts.append((SPRAYING, "high", {"names": names, "threshold": spray, "window_seconds": spray_window}))
            db.commit()
        for rule, severity, fields in alerts:  # written only once the claim is committed
            _write(rule, severity, request_id, **fields)
    except Exception:  # detection must never decide a sign-in
        pass


def _mfa_failed(account: str | None, now: float, request_id: str | None = None) -> None:
    limit, window = settings.alert_mfa_failures, settings.alert_mfa_window_seconds
    if not limit or not account:
        return
    try:
        with SessionLocal() as db:
            failures = _count(db, MFA_FAILED, account, window, now)
            alert = failures >= limit and _claim(db, "mfa_failures", account, window, now)
            db.commit()
        if alert:
            _write("mfa_failures", "high", request_id, account=account, count=failures, threshold=limit, window_seconds=window)
    except Exception:
        pass


def break_glass(account: str, minutes: int) -> None:
    """Every break-glass access alerts (the patient id is in the audit trail, not the log)."""
    try:
        _write("break_glass", "high", _request_id(), account=account, minutes=minutes)
    except Exception:
        pass


def passkey_counter_rollback(account: str | None) -> None:
    try:
        _write("passkey_counter_rollback", "critical", _request_id(), account=account)
    except Exception:
        pass
