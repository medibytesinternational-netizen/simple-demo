"""Give a staff member a one-time reset code from the server: ``python -m app.issue_reset_code u_arjun`` (from backend/).

For onboarding and for recovery when no Admin can do it in the app. The code is the same as an Admin's (32 random
bytes, 15 minutes, single use, only its SHA-256 stored): the operator hands it over in person and the person chooses
their own password with it under "Use a reset code" on the sign-in page, so the operator never chooses or knows a
password (ASVS 6.4.1, 6.4.6). It is printed once, to this terminal only; it is never logged or stored in plain text.
"""

from __future__ import annotations

import sys

from .db import SessionLocal, init_db
from .services import identity, password_reset


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Usage: python -m app.issue_reset_code <user_id>", file=sys.stderr)
        return 2
    init_db()
    target = identity.DIRECTORY.get(argv[0])
    if target is None:
        print(f"No active staff member {argv[0]}; nothing was issued.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        code, expires_at = password_reset.issue(db, target, None)
    print(f"Reset code for {target.id}, valid until {expires_at.replace('T', ' ')}. Hand it over in person:\n{code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
