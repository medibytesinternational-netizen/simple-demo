"""Reset one person's authenticator from the server:
``python -m app.reset_mfa <user_id> [--identity-check "in person, hospital ID badge checked"]`` (from backend/).
The identity check is audited (ASVS 6.4.4); MFA_RESET_REQUIRES_IDENTITY_CHECK=1 makes it required.

For the operator when no other Admin can do it in the app (an Admin who lost their phone and their backup codes).
Forgets the authenticator, every passkey (marked removed, never deleted) and the backup codes, ends every session of
the person, and writes an audit entry naming the operator command line. The person then sets up a new authenticator
at their next sign-in (MFA_MODE=enforce) or from their account menu, and may register passkeys again.
"""

from __future__ import annotations

import sys

from .db import SessionLocal, init_db
from .services import identity, mfa


def main(argv: list[str]) -> int:
    note = None
    if len(argv) == 3 and argv[1] == "--identity-check":
        argv, note = argv[:1], argv[2]
    if len(argv) != 1:
        print('Usage: python -m app.reset_mfa <user_id> [--identity-check "how their identity was checked"]', file=sys.stderr)
        return 2
    if problem := mfa.identity_check_problem(note):
        print(f"{problem}; nothing was changed.", file=sys.stderr)
        return 1
    init_db()
    user_id = argv[0]
    if user_id not in identity.DIRECTORY:
        print(f"No active staff member {user_id}; nothing was changed.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        mfa.reset(db, user_id, actor_type="system", actor_name="Operator command line", identity_check=note)
    print(f"The authenticator, passkeys and backup codes of {user_id} were reset and their sessions ended.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
