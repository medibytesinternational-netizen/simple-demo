"""Reset one person's authenticator from the server (from backend/):
``python -m app.reset_mfa <user_id> [--identity-check "in person, hospital ID badge checked"] [--reason "why"]
[--operator "your name"]``. The identity check is audited (ASVS 6.4.4); MFA_RESET_REQUIRES_IDENTITY_CHECK=1 makes it
required. --reason and --operator are required for a Senior Doctor or Admin account, which only the operator recovers
(D-AZ-06); both go into the audit entry with the server account the command ran under.

For the operator when no other Admin can do it in the app (an Admin who lost their phone and their backup codes).
Forgets the authenticator, every passkey (marked removed, never deleted) and the backup codes, ends every session of
the person, and writes an audit entry naming the operator command line. The person then sets up a new authenticator
at their next sign-in (MFA_MODE=enforce) or from their account menu, and may register passkeys again.
"""

from __future__ import annotations

import os
import sys

from .config import operator_refusal, settings
from .db import SessionLocal, init_db
from .errors import UserFacingError
from .services import identity, mfa, password_reset

USAGE = ('Usage: python -m app.reset_mfa <user_id> [--identity-check "how their identity was checked"] '
         '[--reason "why"] [--operator "your name"]')


def parse(argv: list[str], names: tuple[str, ...]) -> tuple[str, dict[str, str]] | None:
    """(user id, {flag: value}) for one user id and each named flag at most once with a value; None otherwise."""
    user_ids, flags, rest = [], {}, list(argv)
    while rest:
        word = rest.pop(0)
        if word in names and rest and word not in flags:
            flags[word] = rest.pop(0)
        elif word.startswith("--"):
            return None
        else:
            user_ids.append(word)
    return (user_ids[0], flags) if len(user_ids) == 1 else None


def os_account() -> str | None:
    """The server account this process runs as, for the audit entry (evidence beside the name the operator types).
    Asked of the operating system, never read from USER, LOGNAME or USERNAME, which anyone can set: the effective
    uid's name on POSIX, the process token's user on Windows (GetUserNameW). None when it cannot be determined, and a
    Senior or Admin recovery is then refused (password_reset.operator_record)."""
    try:
        if os.name == "posix":
            import pwd

            return pwd.getpwuid(os.geteuid()).pw_name or None
        return os.getlogin() or None
    except (KeyError, OSError):
        return None


def main(argv: list[str]) -> int:
    args = parse(argv, ("--identity-check", "--reason", "--operator"))
    if args is None:
        print(USAGE, file=sys.stderr)
        return 2
    user_id, flags = args
    note = flags.get("--identity-check")
    if problem := mfa.identity_check_problem(note):
        print(f"{problem}; nothing was changed.", file=sys.stderr)
        return 1
    if refusal := operator_refusal(settings):
        print(refusal, file=sys.stderr)
        return 1
    init_db()
    target = identity.DIRECTORY.get(user_id)
    if target is None:
        print(f"No active staff member {user_id}; nothing was changed.", file=sys.stderr)
        return 1
    try:
        record = password_reset.operator_record(target, flags.get("--reason"), flags.get("--operator"), os_account())
    except UserFacingError as problem:
        print(f"{problem}; nothing was changed.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        mfa.reset(db, user_id, actor_type="system", actor_name=password_reset.OPERATOR_ACTOR, identity_check=note,
                  operator=record)
        password_reset.note_both_steps(db, target, "mfa_reset", record)
    print(f"The authenticator, passkeys and backup codes of {user_id} were reset and their sessions ended.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
