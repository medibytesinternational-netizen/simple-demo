"""In-app sign-in security notices to their owner (ASVS 6.3.5, 6.3.7). Off unless USER_NOTICES=on.

* Credential changes (6.3.7): written by timeline.add_audit for the audit actions in CREDENTIAL_CHANGES, in the same
  transaction as the change and its audit entry, so a notice exists exactly when the change does. Every way a
  credential changes is covered, the in-app routes and the operator commands alike, because they all audit.
* Suspicious attempts (6.3.5): a failed sign-in naming a real account, and a sign-in with the right password but a
  wrong second step, queued by security_alerts and written on its background thread: a sign-in never waits for a
  notice, and a failed write is dropped without touching the sign-in. Repeats add to the person's open notice of
  that kind (count), so a guessing run makes one notice, not thousands.

Shown only to the person it is about (routes/auth.py: the query is keyed on the signed-in user, and on PostgreSQL
the hospital's row-level security applies too); dismissing one needs the same owner. No IP address or browser
detail exists to show (approved Phase 2 decision), so "unusual location or client" is out of reach.

The wording below is PROVISIONAL, pending the hospital's approval of the events and the text.
"""

from __future__ import annotations

import logging

from sqlalchemy import update

from ..config import settings
from ..db import SessionLocal, utcnow
from ..models import UserNotice

FAILED_SIGN_INS, FAILED_SECOND_STEP = "failed_sign_ins", "failed_second_step"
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


def suspicious(user_id: str, kind: str) -> None:
    """One more failed attempt of this kind on this account (background thread only; never raises)."""
    if not enabled():
        return
    try:
        from .timeline import new_id

        now = utcnow()
        with SessionLocal() as db:
            added = db.execute(
                update(UserNotice)
                .where(UserNotice.user_id == user_id, UserNotice.kind == kind, UserNotice.dismissed_at.is_(None), *_hospital())
                .values(count=UserNotice.count + 1, last_at=now)
            ).rowcount
            if not added:  # shortcut: two processes can both open one at once (two notices, both right); fine at this scale
                db.add(UserNotice(id=new_id("ntc"), user_id=user_id, kind=kind, count=1, created_at=now, last_at=now))
            db.commit()
    except Exception:  # a notice must never change a sign-in
        logging.getLogger("medibytes.auth").warning("A sign-in security notice could not be written")


def text(notice: UserNotice) -> str:
    if notice.kind == FAILED_SIGN_INS:
        return f"{notice.count} failed sign-in attempt(s) used your user name" + NOT_YOU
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
