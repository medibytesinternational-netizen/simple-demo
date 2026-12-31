"""Give a staff member a one-time reset code from the server (from backend/):
``python -m app.issue_reset_code <user_id> [--reason "why"] [--operator "your name"]``.
--reason and --operator are required for a Senior Doctor or Admin account, which only this command recovers (D-AZ-06);
both go into the audit entry with the server account the command ran under.

For onboarding and for recovery when no Admin can do it in the app. The code is the same as an Admin's (32 random
bytes, 15 minutes, single use, only its SHA-256 stored): the operator hands it over in person and the person chooses
their own password with it under "Use a reset code" on the sign-in page, so the operator never chooses or knows a
password (ASVS 6.4.1, 6.4.6). It is printed once, to this terminal only; it is never logged or stored in plain text.
"""

from __future__ import annotations

import sys

from .config import operator_refusal, settings
from .db import SessionLocal, init_db
from .errors import UserFacingError
from .reset_mfa import os_account, parse
from .services import identity, password_reset

USAGE = 'Usage: python -m app.issue_reset_code <user_id> [--reason "why"] [--operator "your name"]'


def main(argv: list[str]) -> int:
    args = parse(argv, ("--reason", "--operator"))
    if args is None:
        print(USAGE, file=sys.stderr)
        return 2
    user_id, flags = args
    if refusal := operator_refusal(settings):
        print(refusal, file=sys.stderr)
        return 1
    init_db()
    target = identity.DIRECTORY.get(user_id)
    if target is None:
        print(f"No active staff member {user_id}; nothing was issued.", file=sys.stderr)
        return 1
    try:
        record = password_reset.operator_record(target, flags.get("--reason"), flags.get("--operator"), os_account())
    except UserFacingError as problem:
        print(f"{problem}; nothing was issued.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        code, expires_at = password_reset.issue(db, target, None, operator=record)
        password_reset.note_both_steps(db, target, "password_reset_code_issued", record)
    print(f"Reset code for {target.id}, valid until {expires_at.replace('T', ' ')}. Hand it over in person:\n{code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
