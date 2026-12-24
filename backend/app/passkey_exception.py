"""Record or withdraw an exception for passkeys stored in a person's own computer (from backend/).

    python -m app.passkey_exception <user_id> allow --it-approver NAME --department-approver NAME --reason TEXT
    python -m app.passkey_exception <user_id> withdraw [--reason TEXT]

By default a passkey must be a security key or a phone, never one stored in a shared ward computer. An exception is
for a computer assigned to one person with their own Windows login, approved by the IT/security lead and the
department head (two different people, both named here). It is audited with both names and the reason. Withdrawing
it removes the person's passkeys stored in a computer and, if any, ends their sessions.

The kind of passkey is reported by the browser (attestation is "none"), so the server enforces the recorded policy,
not a guarantee about the hardware.
"""

from __future__ import annotations

import argparse
import sys

from .db import SessionLocal, init_db
from .services import identity, passkeys


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.passkey_exception", add_help=True)
    parser.add_argument("user_id")
    parser.add_argument("action", choices=("allow", "withdraw"))
    parser.add_argument("--it-approver", default="")
    parser.add_argument("--department-approver", default="")
    parser.add_argument("--reason", default="")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # a usage error: argparse has printed it
        return 2 if exc.code else 0
    init_db()
    if args.user_id not in identity.DIRECTORY:
        print(f"No active staff member {args.user_id}; nothing was changed.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        try:
            removed = passkeys.set_platform_exception(
                db, args.user_id, allowed=args.action == "allow", it_approver=args.it_approver,
                department_approver=args.department_approver, reason=args.reason)
        except passkeys.PasskeyError as exc:
            print(f"{exc}; nothing was changed.", file=sys.stderr)
            return 1
    if args.action == "allow":
        print(f"{args.user_id}: a passkey stored in their own computer is now allowed (recorded and audited).")
    else:
        print(f"{args.user_id}: exception withdrawn; {removed} passkey(s) stored in a computer removed"
              f"{' and their sessions ended' if removed else ''}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
