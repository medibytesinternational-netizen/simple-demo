"""Suspicious-login detection, log only (Phase 4, task 1). Watches the security events and writes an ``alert`` event
on the same ``medibytes.security`` logger when a pattern crosses a threshold:

* account_failures: one typed name failed (wrong password, or refused while throttled) N times in a window;
* password_spraying: failed sign-ins for M different names within a window;
* mfa_failures: one account gave a wrong authenticator code, backup code or passkey N times in a window;
* passkey_counter_rollback: always, once per event (the passkey is already blocked for review);
* break_glass_frequency: one person declared break-glass N times in a window (off unless a threshold is set);
* read_trail_failures: N patient reads could not be recorded in a window (counted in this process, no database).

It never blocks a sign-in, locks an account or notifies anyone outside the log: a SIEM or the platform's log
collector picks the alerts up from standard error. Thresholds come from settings (SECURITY_ALERT_*); the defaults
are provisional, pending the lead's approval; 0 turns a rule off.

The counters live in the security_alert_counters table, so every worker shares them. Each count is one conditional
UPDATE, and an alert is claimed with a conditional UPDATE on its last_alert_at, so two workers never both write the
same alert: after an alert, that rule stays quiet for that name (or hospital-wide, for spraying) until its window
has passed. Only INSERT, UPDATE and SELECT are used, which the restricted production login has (no DELETE).

Detection runs on one background thread per process (N1 hardening): a sign-in only hands its event over, so it never
waits for or holds an extra database connection. Pending work is kept per job, subject (an account, or a typed
name's fingerprint) and second: repeats of one subject within one second are merged into one pending count, so a
flood against one account takes one slot a second, not thousands (windows shift by under a second, which the
600-86400 s windows absorb). At most MAX_PENDING entries wait at once (bounded memory).

Delivery guarantees, per process and in memory only (not durable):
* the raw security event is always written to the log first, by security_events, before anything here runs;
* a merged count is applied to the shared counters in one update (one alert claim, so no duplicate alert);
* if the database fails, the count is kept and retried (RETRY_DELAYS), then dropped. The single worker waits through
  those retries (up to 7.5 s an entry), so during a long outage the pending entries can reach MAX_PENDING, and later
  ones are then dropped and reported;
* nothing is dropped silently: a dropped count (queue full, or retries used up) and every failed attempt are tallied
  and written straight to the log as ``alert_events_dropped`` / ``alert_detection_error`` alerts, at most once a
  minute each (never queued, so reporting cannot itself overflow or recurse);
* the worker thread is restarted on the next event, or by flush(), if it has died; pending counts survive that;
* pending counts are lost if the process stops (the raw events in the log are not).

Never stored or written: the typed name (only its keyed fingerprint from security_events), patient ids, passwords,
codes, cookies or tokens; an error is reported by its class name only. Detection can never change a sign-in.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, OrderedDict
from datetime import datetime, timezone

from sqlalchemy import case, delete, func, select, update

from ..config import settings
from ..db import SessionLocal
from ..models import SecurityAlertCounter

SIGN_IN_FAILED, MFA_FAILED, SPRAYING = "sign_in_failed", "mfa_failed", "password_spraying"
BREAK_GLASS_DECLARED = "break_glass_declared"
HOSPITAL_WIDE = "*"

MAX_PENDING = 10_000  # distinct pending (job, subject) entries per process; repeats of one subject are merged
RETRY_DELAYS = (0.5, 2.0, 5.0)  # seconds before each retry when the database fails; then the count is dropped
REPORT_EVERY = 60  # seconds: at most one loss report and one error report per period

_now = time.time  # wall-clock seconds, the same in every worker; replaced in tests
_cv = threading.Condition()
_pending: OrderedDict = OrderedDict()  # (job, subject, whole second) -> [count, last time, first request id, attempts]
_busy = 0  # entries being applied right now
_worker: threading.Thread | None = None
_report_lock = threading.Lock()
_tallies = {"losses": Counter(), "errors": Counter()}
_reported_at = {"losses": float("-inf"), "errors": float("-inf")}
_REPORT = {"losses": ("alert_events_dropped", "high"), "errors": ("alert_detection_error", "medium")}


def _ensure_worker() -> None:
    global _worker
    with _cv:
        if _worker is None or not _worker.is_alive():  # pending counts are module state: the new worker takes them
            _worker = threading.Thread(target=_run, name="security-alerts", daemon=True)
            _worker.start()


def _run() -> None:
    global _busy
    while True:
        with _cv:
            if not _pending:
                _cv.wait(REPORT_EVERY)
                item = None
            else:
                item = _pending.popitem(last=False)
                _busy += 1
        if item is None:
            _report()  # tallies left over once their period has passed
            continue
        (job, subject, _), entry = item
        try:
            job(*subject, entry[1], entry[2], entry[0])
        except Exception as exc:  # database down or slow: keep the count, retry, then report it as dropped
            _retry(item[0], entry, exc)
        finally:
            with _cv:
                _busy -= 1
                _cv.notify_all()


def _retry(key: tuple, entry: list, exc: Exception) -> None:
    job = key[0]
    _tally("errors", type(exc).__name__)
    attempt = entry[3]
    if attempt >= len(RETRY_DELAYS):
        _tally("losses", f"failed:{job.__name__}", entry[0])
        return
    time.sleep(RETRY_DELAYS[attempt])
    with _cv:
        newer = _pending.pop(key, None)  # counts that arrived meanwhile join this one
        _pending[key] = [entry[0] + (newer[0] if newer else 0), newer[1] if newer else entry[1], entry[2], attempt + 1]
        _pending.move_to_end(key, last=False)  # retried first, so counts stay in time order


def _tally(kind: str, key: str, count: int = 1) -> None:
    with _report_lock:
        _tallies[kind][key] += count
    _report()


def _report(force: bool = False) -> None:
    """Write each non-empty tally as one alert, at most once per REPORT_EVERY (unless forced). Straight to the log,
    never through the queue, so a failure here cannot loop back."""
    for kind, (rule, severity) in _REPORT.items():
        with _report_lock:
            tally = _tallies[kind]
            if not tally or (not force and _now() - _reported_at[kind] < REPORT_EVERY):
                continue
            counts, _tallies[kind] = dict(tally), Counter()
            _reported_at[kind] = _now()
        _write(rule, severity, None, counts=counts, total=sum(counts.values()))


def _submit(job, *subject, now: float, request_id: str | None) -> None:
    """Hand one event to the worker: merged into the pending count for this job and subject, or a new entry; dropped
    and tallied (never silently) when MAX_PENDING other entries are already waiting."""
    _ensure_worker()
    key, dropped = (job, subject, int(now)), False
    with _cv:
        entry = _pending.get(key)
        if entry is not None:
            entry[0] += 1
            entry[1] = now
        elif len(_pending) >= MAX_PENDING:
            dropped = True
        else:
            _pending[key] = [1, now, request_id, 0]
        _cv.notify()
    if dropped:
        _tally("losses", f"overflow:{job.__name__}")


def pending() -> int:
    """Distinct entries waiting (for tests and diagnostics)."""
    with _cv:
        return len(_pending)


def flush() -> None:
    """Wait until every pending count has been applied or reported, then write any outstanding tallies (tests, and an
    orderly shutdown)."""
    _ensure_worker()
    with _cv:
        _cv.wait_for(lambda: not _pending and not _busy)
    _report(force=True)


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


def _count(db, rule: str, subject: str, window: int, now: float, n: int = 1) -> int:
    """``n`` more failures for this rule and subject; returns the failures in the current window (it restarts once the
    first failure in it is older than ``window``)."""
    _ensure_row(db, rule, subject)
    stale = SecurityAlertCounter.window_start < now - window
    return db.execute(
        update(SecurityAlertCounter).where(*_key(rule, subject))
        .values(failures=case((stale, n), else_=SecurityAlertCounter.failures + n),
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

    try:  # never raises: a failed log write must not make the worker retry (and double-count) a committed count
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": "alert", "rule": rule,
                 "severity": severity, "tenant": settings.tenant_id, "mode": "log_only", "request_id": request_id}
        entry.update({k: v for k, v in fields.items() if v is not None})
        log.info(json.dumps(entry, separators=(",", ":")))
    except Exception:
        pass


def failed_sign_in(name_fp: str, account: str | None = None) -> None:
    """A sign-in for this name fingerprint failed or was refused while throttled (account: its id, when known)."""
    _submit(_failed_sign_in, name_fp, account, now=_now(), request_id=_request_id())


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
        _submit(_notice, account, kind, now=_now(), request_id=None)


def _notice(account: str, kind: str, now: float, request_id: str | None = None, n: int = 1) -> None:
    from . import user_notices

    user_notices.add_suspicious(account, kind, n)  # raises on a database error, so the worker retries


def mfa_failed(account: str | None) -> None:
    _submit(_mfa_failed, account, now=_now(), request_id=_request_id())


def _failed_sign_in(name_fp: str, account: str | None, now: float, request_id: str | None = None, n: int = 1) -> None:
    """Apply ``n`` failures for one name. Raises on a database error (the worker retries); never raises otherwise."""
    per_name, per_name_window = settings.alert_account_failures, settings.alert_account_window_seconds
    spray, spray_window = settings.alert_spray_names, settings.alert_spray_window_seconds
    if not per_name and not spray:
        return
    alerts = []
    with SessionLocal() as db:
        failures = _count(db, SIGN_IN_FAILED, name_fp, per_name_window, now, n)  # spraying reads last_at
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


def _mfa_failed(account: str | None, now: float, request_id: str | None = None, n: int = 1) -> None:
    limit, window = settings.alert_mfa_failures, settings.alert_mfa_window_seconds
    if not limit or not account:
        return
    with SessionLocal() as db:  # a database error propagates: the worker retries
        failures = _count(db, MFA_FAILED, account, window, now, n)
        alert = failures >= limit and _claim(db, "mfa_failures", account, window, now)
        db.commit()
    if alert:
        _write("mfa_failures", "high", request_id, account=account, count=failures, threshold=limit, window_seconds=window)


def break_glass(account: str, minutes: int) -> None:
    """Every break-glass access alerts (the patient id is in the audit trail, not the log), and counts towards the
    frequency rule."""
    try:
        _write("break_glass", "high", _request_id(), account=account, minutes=minutes)
    except Exception:
        pass
    if settings.alert_break_glass_count:
        _submit(_break_glass_declared, account, now=_now(), request_id=_request_id())


def _break_glass_declared(account: str, now: float, request_id: str | None = None, n: int = 1) -> None:
    limit, window = settings.alert_break_glass_count, settings.alert_break_glass_window_seconds
    if not limit:
        return
    with SessionLocal() as db:  # a database error propagates: the worker retries
        count = _count(db, BREAK_GLASS_DECLARED, account, window, now, n)
        alert = count >= limit and _claim(db, "break_glass_frequency", account, window, now)
        db.commit()
    if alert:
        _write("break_glass_frequency", "high", request_id, account=account, count=count, threshold=limit,
               window_seconds=window)


_trail = {"start": float("-inf"), "count": 0, "alerted": False, "errors": Counter()}
_trail_lock = threading.Lock()


def read_trail_failed(error: str) -> None:
    """A patient read could not be recorded (N2). Counted in memory, so it works while the database is down; one
    alert per window once the threshold is reached, written straight to the log. Never raises, never queues."""
    try:
        limit, window = settings.alert_read_trail_failures, settings.alert_read_trail_window_seconds
        if not limit:
            return
        now = _now()
        with _trail_lock:
            if now - _trail["start"] >= window:
                _trail.update(start=now, count=0, alerted=False, errors=Counter())
            _trail["count"] += 1
            _trail["errors"][error] += 1
            if _trail["alerted"] or _trail["count"] < limit:
                return
            _trail["alerted"] = True
            count, errors = _trail["count"], dict(_trail["errors"])
        _write("read_trail_failures", "high", _request_id(), count=count, threshold=limit, window_seconds=window,
               errors=errors, note="later failures in this window are in the read_trail_failed events")
    except Exception:
        pass


def passkey_counter_rollback(account: str | None) -> None:
    try:
        _write("passkey_counter_rollback", "critical", _request_id(), account=account)
    except Exception:
        pass
