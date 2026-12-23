"""Set a staff member's sign-in password: ``python -m app.set_password u_arjun`` (run from backend/).

The password is read from the terminal without echo, never from the command line or a file.
"""

from __future__ import annotations

import getpass
import sys

from .db import SessionLocal, init_db
from .services import auth


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Usage: python -m app.set_password <user_id>", file=sys.stderr)
        return 2
    init_db()
    password = getpass.getpass(f"New password (at least {auth.MIN_PASSWORD_LENGTH} characters): ")
    if password != getpass.getpass("Repeat it: "):
        print("The two passwords differ; nothing was changed.", file=sys.stderr)
        return 1
    try:
        with SessionLocal() as db:
            auth.set_password(db, argv[0], password)
    except ValueError as exc:
        print(f"{exc}; nothing was changed.", file=sys.stderr)
        return 1
    print(f"Password set for {argv[0]}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
