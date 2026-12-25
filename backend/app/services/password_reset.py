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
from ..models import PasswordResetCode, StaffUser
from . import auth, identity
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


def issue(db: Session, target: identity.User, admin: identity.User | None) -> tuple[str, str]:
    """(code to hand over, expiry as ISO text). The caller checked the Admin's permission and recent password;
    admin None is the server operator, who has shell access instead."""
    if admin is not None and target.id == admin.id:
        raise UserFacingError("Change your own password from your account menu instead")
    auth.ensure_staff_row(db, target)
    now = auth._now()
    db.execute(update(PasswordResetCode).where(PasswordResetCode.user_id == target.id, PasswordResetCode.used_at.is_(None),
                                               *_hospital()).values(used_at=now))
    text = base64.b32encode(secrets.token_bytes(RESET_CODE_BYTES)).decode().rstrip("=")
    expires = now + timedelta(minutes=RESET_CODE_MINUTES)
    db.add(PasswordResetCode(code_hash=_hash(text), user_id=target.id, issued_by=admin.id if admin else OPERATOR,
                             created_at=now, expires_at=expires))
    by_operator = {"actor_type": "system", "actor_name": "Operator command line"} if admin is None else {}
    add_audit(db, "password_reset_code_issued", "user", target.id, meta={"expires_at": expires.isoformat(timespec="seconds")},
              **by_operator)
    db.commit()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4)), expires.isoformat(timespec="seconds")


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
