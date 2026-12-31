"""In-app sign-in security notices to their owner (ASVS 6.3.5, 6.3.7). Off unless USER_NOTICES=on.

* Credential changes (6.3.7): written by timeline.add_audit for the audit actions in CREDENTIAL_CHANGES, in the same
  transaction as the change and its audit entry, so a notice exists exactly when the change does. Every way a
  credential changes is covered, the in-app routes and the operator commands alike, because they all audit.
* Suspicious attempts (6.3.5): a failed sign-in naming a real account, and a sign-in with the right password but a
  wrong second step, queued by security_alerts and written on its background thread: a sign-in never waits for a
  notice, and a failed write is dropped without touching the sign-in. Repeats add to the person's open notice of
  that kind (count), so a guessing run makes one notice, not thousands.
* A sign-in after a run of failed attempts (6.3.5): written during the successful sign-in (after_failures), with the
  count read from the sign-in throttle, which records every attempt before the password is checked. Best effort: a
  failed write is logged and dropped, never failing the sign-in. One notice per run: a later sign-in in the same run
  only raises its count when more failures came in.

Shown only to the person it is about (routes/auth.py: the query is keyed on the signed-in user, and on PostgreSQL
the hospital's row-level security applies too); dismissing one needs the same owner. No IP address or browser
detail exists to show (approved Phase 2 decision), so "unusual location or client" is out of reach.

The wording below is PROVISIONAL, pending the hospital's approval of the events and the text.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select, update

from ..config import settings
from ..db import SessionLocal, utcnow
from ..models import UserNotice

FAILED_SIGN_INS, FAILED_SECOND_STEP = "failed_sign_ins", "failed_second_step"
SIGNED_IN_AFTER_FAILURES = "signed_in_after_failures"
AFTER_FAILURES_MIN = 3  # PROVISIONAL: failed attempts on the account before a sign-in that is reported (ASVS 6.3.5)
# A throttle run lasts until 15 quiet minutes after its last failure and the end of any lock (at most 15 more minutes),
# so an earlier report within 30 minutes may still be about the same run.
AFTER_FAILURES_WINDOW = timedelta(minutes=30)
CREDENTIAL_CHANGES = {
    "password_change": "Your password was changed",
    "password_reset": "Your password was set with a reset code",
    "password_reset_code_issued": "A password reset code was issued for your account",
    "mfa_enrolled": "An authenticator app was set up for your account",
    "mfa_backup_codes_replaced": "New backup codes were made for your account",
    "mfa_reset": "Your authenticator app, passkeys and backup codes were reset",
    "passkey_registered": "A passkey was added to your account",
    "passkey_removed": "A passkey was removed from your account",
    "passkey_blocked_for_review": "One of your passkeys was blocked because it may have been copied",
}
_BY = {"admin": " by an Admin", "operator": " by the server operator", "self": ""}
NOT_YOU = ". If this was not you, tell an Admin now."
# actor None on a credential change: an automatic security check (e.g. "Passkey counter check"), never a person.
AUTOMATIC = ". The security system did this automatically. Tell an Admin so they can review it."
OPERATOR_COMMAND_LINE = "Operator command line"  # actor_name of every operator command (set_password, reset_mfa, ...)
MAX_SHOWN = 20


def enabled() -> bool:
    return settings.user_notices == "on"


def _hospital() -> list:
    return [UserNotice.tenant_id == settings.tenant_id] if hasattr(UserNotice, "tenant_id") else []


def on_audit(db, action: str, user_id: str, actor_type: str, actor_id: str | None, actor_name: str | None = None) -> None:
    """Called by add_audit for an entry about a user: a credential change becomes that person's notice."""
    if not enabled() or action not in CREDENTIAL_CHANGES:
        return
    from .timeline import new_id

    if actor_type == "system":  # only the operator commands are a person; any other system actor is automatic
        actor = "operator" if actor_name == OPERATOR_COMMAND_LINE else None
    else:
        actor = "self" if actor_id in (None, user_id) else "admin"
    now = utcnow()
    db.add(UserNotice(id=new_id("ntc"), user_id=user_id, kind=action, actor=actor, count=1, created_at=now, last_at=now))


def add_suspicious(user_id: str, kind: str, n: int = 1) -> None:
    """``n`` more failed attempts of this kind on this account (the alert worker; raises on a database error so the
    worker can retry the merged count)."""
    if not enabled():
        return
    from .timeline import new_id

    now = utcnow()
    with SessionLocal() as db:
        added = db.execute(
            update(UserNotice)
            .where(UserNotice.user_id == user_id, UserNotice.kind == kind, UserNotice.dismissed_at.is_(None), *_hospital())
            .values(count=UserNotice.count + n, last_at=now)
        ).rowcount
        if not added:  # shortcut: two processes can both open one at once (two notices, both right); fine at this scale
            db.add(UserNotice(id=new_id("ntc"), user_id=user_id, kind=kind, count=n, created_at=now, last_at=now))
        db.commit()


def after_failures(db, user_id: str, failed: int, run_ended: bool = False) -> None:
    """A successful sign-in that follows at least AFTER_FAILURES_MIN failed sign-in attempts in the current throttle
    run (``failed``, from login_limits.recent_failures: wrong passwords, and wrong second steps or right passwords whose
    second step was never finished) tells the owner that someone may have guessed the password (ASVS 6.3.5).
    ``run_ended``: this sign-in came from a browser not remembered for the account, so it cleared the run's count.
    Account id and a count only. Never raises: a notice must not undo a sign-in that succeeded."""
    if not enabled() or failed < AFTER_FAILURES_MIN:
        return
    try:
        _record_after_failures(db, user_id, failed, run_ended)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass  # the connection itself failed; the request's own error handling deals with it
        logging.getLogger("medibytes.auth").warning("A sign-in notice could not be written; the sign-in went ahead")


def _record_after_failures(db, user_id: str, failed: int, run_ended: bool) -> None:
    """One notice per run: an earlier report of this run that already holds this many failures is enough; one still
    open gets the higher count. A remembered browser's sign-in leaves the run going, so a report from the last 30
    minutes may be of this run; a sign-in from any other browser ended the run it reported, so it always reports.
    shortcut: a run reported at a remembered browser and then finished at another browser with no more failures is
    reported twice (the run has no id to tell); two sign-ins at the same instant can both report."""
    from .timeline import new_id

    now = utcnow()
    reported = db.scalars(select(UserNotice).where(
        UserNotice.user_id == user_id, UserNotice.kind == SIGNED_IN_AFTER_FAILURES,
        UserNotice.last_at >= now - AFTER_FAILURES_WINDOW, *_hospital()).order_by(UserNotice.last_at.desc())).first()
    if reported is not None and reported.count >= failed and not run_ended:
        return
    if reported is not None and reported.dismissed_at is None and reported.count < failed:
        reported.count, reported.last_at = failed, now
    else:
        db.add(UserNotice(id=new_id("ntc"), user_id=user_id, kind=SIGNED_IN_AFTER_FAILURES, count=failed,
                          created_at=now, last_at=now))
    db.commit()


def text(notice: UserNotice) -> str:
    if notice.kind == FAILED_SIGN_INS:
        return f"{notice.count} failed sign-in attempt(s) used your user name" + NOT_YOU
    if notice.kind == SIGNED_IN_AFTER_FAILURES:
        return (f"You signed in after {notice.count} failed attempt(s) on your user name. If those were not you, change "
                "your password and tell an Admin.")
    if notice.kind == FAILED_SECOND_STEP:
        return f"{notice.count} sign-in attempt(s) had your correct password but a wrong second step. Change your password" + NOT_YOU
    if notice.actor is None:
        return CREDENTIAL_CHANGES[notice.kind] + AUTOMATIC
    return CREDENTIAL_CHANGES[notice.kind] + _BY[notice.actor] + NOT_YOU


def open_for(db, user_id: str) -> list[dict]:
    """The person's own notices not yet dismissed, newest first."""
    if not enabled():
        return []
    rows = (db.query(UserNotice).filter(UserNotice.user_id == user_id, UserNotice.dismissed_at.is_(None), *_hospital())
            .order_by(UserNotice.last_at.desc()).limit(MAX_SHOWN).all())
    return [{"id": row.id, "kind": row.kind, "text": text(row), "count": row.count,
             "at": row.last_at.isoformat(timespec="seconds")} for row in rows]


def dismiss(db, user_id: str, notice_id: str) -> bool:
    """Dismiss one of the person's own notices; False when there is no such open notice of theirs."""
    done = db.execute(update(UserNotice).where(UserNotice.id == notice_id, UserNotice.user_id == user_id,
                                               UserNotice.dismissed_at.is_(None), *_hospital())
                      .values(dismissed_at=utcnow())).rowcount
    db.commit()
    return done == 1
