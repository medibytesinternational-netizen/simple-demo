"""Give a staff member another role, from the server: ``python -m app.set_role <user_id> <role>`` (from backend/).

Operator only; there is no role editing in the app. In one transaction it changes the users row, ends every session
the person has (they sign in again and get the new role) and writes an audit entry with the old and new role.
Roles: doctor (Admin), senior_doctor, junior_doctor, nurse. Clinical PostgreSQL mode only: elsewhere roles are the
list in code (identity.USERS).

A role changed directly in SQL instead is still enforced (each session's role is checked on every request, so the
person's sessions end at their next request on any worker), but the change itself is not in the audit trail.
"""

from __future__ import annotations

import sys

from .db import SessionLocal, init_db
from .errors import UserFacingError
from .services import auth


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: python -m app.set_role <user_id> <role>", file=sys.stderr)
        return 2
    init_db()
    user_id, role = argv
    try:
        with SessionLocal() as db:
            before, ended = auth.change_role(db, user_id, role)
    except UserFacingError as exc:
        print(f"{exc}; nothing was changed.", file=sys.stderr)
        return 1
    print(f"{user_id}: role {before} -> {role}; {ended} session(s) ended.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
