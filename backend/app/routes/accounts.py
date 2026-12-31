"""Admin account recovery: a one-time password reset code, and resetting someone's authenticator.

Both need the manage_accounts permission (Admin only) and a password re-entered in this session in the last five
minutes (auth.require_recent_password). Neither works on one's own account: one's own password is changed from
the account menu, and an Admin who has lost their own authenticator asks the operator to run
``python -m app.reset_mfa``. Only active people in the hospital's directory can be chosen.

D-AZ-06: Senior Doctor and Admin accounts are not recovered here at all (403, logged): only the operator command line
(app.issue_reset_code, app.reset_mfa) recovers them, with a reason and the operator's name in the audit trail.

Separation of duties: one Admin cannot both reset a person's authenticator and issue that person a reset code within
SEPARATION (either order), or a single Admin could take over both factors and act as that person. A second Admin,
or the operator command line, does the other step.

For the same reason an Admin may not issue a code for someone whose sign-in asks for no second factor (everyone while
MFA_MODE=off): the code alone would sign the Admin in as them. The operator issues it (``python -m
app.issue_reset_code``). RESET_CODE_REQUIRES_SECOND_FACTOR=0 switches this rule off.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db, utcnow
from ..models import AuditEntry, PasswordResetCode, StaffUser
from ..services import auth, identity, mfa, passkeys, password_reset, policy, security_events

STRICT = ConfigDict(extra="forbid")
router = APIRouter()

MANAGE = [Depends(identity.require("manage_accounts"))]
HIGH_RISK = [*MANAGE, Depends(auth.require_recent_password)]
SEPARATION = timedelta(hours=24)


def _other_person(user_id: str) -> identity.User:
    target = identity.DIRECTORY.get(user_id)
    if target is None:
        raise HTTPException(404, "No active staff member with that id")
    if target.id == identity.acting_user().id:
        raise policy.refuse(policy.OWN_ACCOUNT, "Not for your own account: use your account menu, or ask the operator",
                            action="manage_accounts")
    if target.role in password_reset.OPERATOR_ONLY_ROLES:
        raise policy.refuse(policy.OPERATOR_ONLY, password_reset.OPERATOR_ONLY, action="manage_accounts")
    return target


def _hospital(model) -> list:
    return [model.tenant_id == settings.tenant_id] if hasattr(model, "tenant_id") else []


def _hold_and_separate(db: Session, target: identity.User, admin: identity.User,
                       doing: Literal["reset_code", "mfa_reset"]) -> None:
    """Refuse (403) if this Admin did the other recovery step for this person within SEPARATION.

    First a write on the person's users row: it holds PostgreSQL's row lock (SQLite's write lock) until the action
    commits, so two recovery requests for one person run one after the other and the second sees the first; the
    check and the action are one transaction. Reset codes are matched by issued_by (real time); authenticator resets
    by their audit entry's acting user (stamped with db.utcnow, so compared with it)."""
    auth.ensure_staff_row(db, target)
    db.execute(update(StaffUser).where(StaffUser.id == target.id, *_hospital(StaffUser)).values(is_active=StaffUser.is_active))
    if doing == "mfa_reset":
        done = "issued a password reset code"
        clash = db.query(PasswordResetCode.code_hash).filter(
            PasswordResetCode.user_id == target.id, PasswordResetCode.issued_by == admin.id,
            PasswordResetCode.created_at >= auth._now() - SEPARATION, *_hospital(PasswordResetCode)).first() is not None
    else:
        done = "reset the authenticator"
        entries = db.query(AuditEntry.meta).filter(
            AuditEntry.action == "mfa_reset", AuditEntry.entity_type == "user", AuditEntry.entity_id == target.id,
            AuditEntry.created_at >= utcnow() - SEPARATION, *_hospital(AuditEntry)).all()
        clash = any(((meta or {}).get("context") or {}).get("user_id") == admin.id for (meta,) in entries)
    if clash:
        db.rollback()  # releases the lock
        security_events.record_account_event(security_events.ADMIN_SEPARATION_REFUSED, account=target.id, status=403,
                                             actor=admin.id)
        raise HTTPException(403, f"Another Admin must do this: you {done} for this person in the last 24 hours")


@router.get("/accounts", dependencies=MANAGE)
def accounts(db: Session = Depends(get_db)):
    """Active staff with whether each has a password, an authenticator and passkeys (and how many are blocked for
    review: an Admin resolves those with an authenticator reset). No hashes, codes, seeds or key material."""
    rows = []
    for person in identity.USERS:
        staff = db.get(StaffUser, person.id)
        keys = passkeys.registered(db, person.id)
        rows.append({"id": person.id, "name": person.name, "role": person.role,
                     "has_password": bool(staff is not None and staff.password_hash),
                     "mfa_enrolled": mfa.is_enrolled(db, person.id),
                     "passkeys": len(keys),
                     "passkeys_needing_review": sum(row.status == passkeys.REVIEW for row in keys),
                     "mfa_required": mfa.required_for(person),
                     "operator_only": person.role in password_reset.OPERATOR_ONLY_ROLES,
                     "is_self": person.id == identity.acting_user().id})
    return {"accounts": rows, "mfa_mode": mfa.mode()}


@router.post("/accounts/{user_id}/reset-code", dependencies=HIGH_RISK)
def issue_reset_code(user_id: str, db: Session = Depends(get_db)):
    """A one-time code (15 minutes) to hand over in person. Shown once; only its hash is kept."""
    target, admin = _other_person(user_id), identity.acting_user()
    _hold_and_separate(db, target, admin, "reset_code")
    # "verify" only: with "setup" the Admin would be the one enrolling a phone, and with None nothing else is asked.
    if settings.reset_code_requires_second_factor and mfa.sign_in_step(db, target) != "verify":
        db.rollback()  # releases the lock
        security_events.record_account_event(security_events.ADMIN_SEPARATION_REFUSED, account=target.id, status=403,
                                             actor=admin.id)
        raise HTTPException(403, f"{target.name} has no second sign-in step, so a code alone would let you sign in as "
                                 f"them. The server operator issues it: python -m app.issue_reset_code {target.id}")
    code, expires_at = password_reset.issue(db, target, admin)
    return {"code": code, "expires_at": expires_at, "user_id": target.id}


class IdentityCheck(BaseModel):
    model_config = STRICT  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    identity_check: str | None = Field(default=None, max_length=1000)  # length rule: mfa.identity_check_problem


@router.post("/accounts/{user_id}/mfa-reset", dependencies=HIGH_RISK)
def reset_authenticator(user_id: str, body: IdentityCheck | None = None, db: Session = Depends(get_db)):
    """Forget the person's authenticator, passkeys and backup codes and end all their sessions (they lost their
    phone or key, or a passkey was blocked for review). How their identity was checked is audited (ASVS 6.4.4)."""
    target = _other_person(user_id)
    note = body.identity_check if body else None
    if problem := mfa.identity_check_problem(note):
        raise HTTPException(400, problem)
    _hold_and_separate(db, target, identity.acting_user(), "mfa_reset")
    mfa.reset(db, target.id, identity_check=note)
    return {"ok": True, "user_id": target.id}
