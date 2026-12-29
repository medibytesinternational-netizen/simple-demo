"""Admin-assisted password reset, with no e-mail: an Admin creates a one-time code and hands it over in person; the
staff member types it with a new password on the sign-in page.

The code is 32 random bytes (base32, 52 characters, shown in groups of four). Only its SHA-256 is stored; it lasts
RESET_CODE_MINUTES and works once (a conditional UPDATE marks it used, so two requests cannot both use it). Issuing a
new code retires the person's earlier unused ones. Using it sets the password under the one policy
(auth.check_password_policy, breached-list screening included), ends every session the person has, and is audited
like the issue; a wrong, used or expired code is a security event (the audit trail records no failed attempts, as
decided in Phase 5). No entry anywhere holds the code or the password.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..config import settings
from ..errors import UserFacingError
from ..db import utcnow
from ..models import AuditEntry, PasswordResetCode, StaffUser
from . import auth, identity, security_events
from .timeline import add_audit

RESET_CODE_BYTES = 32
RESET_CODE_MINUTES = 15
INVALID = "This reset code is not valid. It may be wrong, used or expired: ask an Admin for a new one"


def _hash(code: str) -> bytes:
    return hashlib.sha256(_normalise(code).encode()).digest()


def _normalise(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _hospital() -> list:
    return [PasswordResetCode.tenant_id == settings.tenant_id] if hasattr(PasswordResetCode, "tenant_id") else []


OPERATOR = "operator"  # issued_by for a code from `python -m app.issue_reset_code` (no Admin in the app)
OPERATOR_ACTOR = "Operator command line"  # actor_name of an audit entry written by an operator command

# D-AZ-06 (2026-12-29): Senior Doctor and Admin accounts are recovered by the operator command line only, never by an
# Admin in the app, so one Admin cannot take over a signing or Admin account (AZ-02). Junior and Nurse keep the Admin flow.
OPERATOR_ONLY_ROLES = frozenset({identity.ADMIN, identity.SENIOR})
OPERATOR_ONLY = ("Senior Doctor and Admin accounts are recovered by the server operator only, not in the app. "
                 "Ask the operator to run the recovery command.")
REASON_MIN, REASON_MAX = 10, 300
OPERATOR_MIN, OPERATOR_MAX = 2, 100


def operator_record(target: identity.User, reason: str | None, operator: str | None, os_account: str | None) -> dict:
    """Audit fields for a recovery run by the operator: why, who ran it (as they named themselves) and the server
    account it ran under. Required for OPERATOR_ONLY_ROLES, kept when given for anyone else; UserFacingError when a
    required one is missing or a given one is out of range (checked before anything is changed)."""
    reason, operator = (reason or "").strip(), (operator or "").strip()
    if target.role in OPERATOR_ONLY_ROLES and not (reason and operator):
        raise UserFacingError("A Senior Doctor or Admin account needs --reason and --operator")
    if target.role in OPERATOR_ONLY_ROLES and not os_account:
        raise UserFacingError("The server account running this command could not be determined")
    if reason and not REASON_MIN <= len(reason) <= REASON_MAX:
        raise UserFacingError(f"The reason needs {REASON_MIN} to {REASON_MAX} characters")
    if operator and not OPERATOR_MIN <= len(operator) <= OPERATOR_MAX:
        raise UserFacingError(f"The operator name needs {OPERATOR_MIN} to {OPERATOR_MAX} characters")
    record = {"reason": reason, "operator": operator, "os_account": os_account} if reason or operator else {}
    return {key: value for key, value in record.items() if value}


def issue(db: Session, target: identity.User, admin: identity.User | None, operator: dict | None = None) -> tuple[str, str]:
    """(code to hand over, expiry as ISO text). The caller checked the Admin's permission and recent password;
    admin None is the server operator, who has shell access instead (operator: operator_record, for the audit)."""
    if admin is not None and target.id == admin.id:
        raise UserFacingError("Change your own password from your account menu instead")
    if admin is not None and target.role in OPERATOR_ONLY_ROLES:  # the route refuses first; this is the backstop
        raise UserFacingError(OPERATOR_ONLY)
    auth.ensure_staff_row(db, target)
    now = auth._now()
    db.execute(update(PasswordResetCode).where(PasswordResetCode.user_id == target.id, PasswordResetCode.used_at.is_(None),
                                               *_hospital()).values(used_at=now))
    text = base64.b32encode(secrets.token_bytes(RESET_CODE_BYTES)).decode().rstrip("=")
    expires = now + timedelta(minutes=RESET_CODE_MINUTES)
    db.add(PasswordResetCode(code_hash=_hash(text), user_id=target.id, issued_by=admin.id if admin else OPERATOR,
                             created_at=now, expires_at=expires))
    by_operator = {"actor_type": "system", "actor_name": OPERATOR_ACTOR} if admin is None else {}
    add_audit(db, "password_reset_code_issued", "user", target.id, meta={"expires_at": expires.isoformat(timespec="seconds"), **(operator or {})}, **by_operator)
    db.commit()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4)), expires.isoformat(timespec="seconds")


OTHER_STEP = {"password_reset_code_issued": "mfa_reset", "mfa_reset": "password_reset_code_issued"}
BOTH_STEPS_WINDOW = timedelta(hours=24)  # as routes/accounts.SEPARATION for two Admin steps


def note_both_steps(db: Session, target: identity.User, done: str, record: dict) -> bool:
    """After an operator recovery step (done: its audit action), log OPERATOR_BOTH_STEPS when the same server account
    did the other step for this Senior or Admin within BOTH_STEPS_WINDOW. Not refused (D-AZ-06 trusts the operator,
    who can change a password hash directly); logged so a full takeover path is reviewed. True when logged."""
    os_account = record.get("os_account")
    if target.role not in OPERATOR_ONLY_ROLES or not os_account:
        return False
    tenant = [AuditEntry.tenant_id == settings.tenant_id] if hasattr(AuditEntry, "tenant_id") else []
    earlier = db.query(AuditEntry.meta).filter(
        AuditEntry.action == OTHER_STEP[done], AuditEntry.entity_type == "user", AuditEntry.entity_id == target.id,
        AuditEntry.actor_name == OPERATOR_ACTOR, AuditEntry.created_at >= utcnow() - BOTH_STEPS_WINDOW, *tenant).all()
    if not any((meta or {}).get("os_account") == os_account for (meta,) in earlier):
        return False
    security_events.record_operator_both_steps(account=target.id, action=done, os_account=os_account,
                                               operator=record.get("operator", ""), reason=record.get("reason", ""))
    return True


def use(db: Session, username: str, code: str, new_password: str) -> str | None:
    """Set a new password with a reset code: the person's id, or None when the name and code do not match a valid,
    unused, unexpired code (one answer for every reason, so nothing is learnt by guessing). The new password is
    checked before the code is spent, so a refused password does not burn the code."""
    row = auth._account(db, username)
    now = auth._now()
    # The code lookup runs for an unknown name or a malformed code too (it matches nothing), so every wrong answer
    # takes the same work (ASVS 6.3.8).
    found = db.query(PasswordResetCode).filter(
        PasswordResetCode.code_hash == _hash(code), PasswordResetCode.user_id == (row.id if row else ""),
        PasswordResetCode.used_at.is_(None), PasswordResetCode.expires_at > now, *_hospital()).first()
    if row is None or found is None or len(_normalise(code)) != (RESET_CODE_BYTES * 8 + 4) // 5:
        return None
    new_hash = auth.hash_password(new_password, row.id)  # raises UserFacingError before anything is spent
    spent = db.execute(
        update(PasswordResetCode)
        .where(PasswordResetCode.code_hash == found.code_hash, PasswordResetCode.used_at.is_(None), *_hospital())
        .values(used_at=now)
    ).rowcount
    if spent != 1:  # another request used it first
        db.rollback()
        return None
    staff = db.get(StaffUser, row.id)
    staff.password_hash = auth.password_pepper.seal(row.id, new_hash)
    auth.revoke_user_sessions(db, row.id, "password_change")
    person = identity.DIRECTORY.get(row.id)
    add_audit(db, "password_reset", "user", row.id, actor_name=person.name if person else row.id, actor_id=row.id,
              meta={"issued_by": found.issued_by, "sessions": "revoked"})
    db.commit()
    return row.id
