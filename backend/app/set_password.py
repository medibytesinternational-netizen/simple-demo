"""Set a staff member's sign-in password: ``python -m app.set_password u_arjun`` (run from backend/).

The password is read from the terminal without echo, never from the command line or a file. In production, and
elsewhere with SET_PASSWORD_BOOTSTRAP_ONLY=1, it only sets the first Admin's password while nobody has one (ASVS 6.4.1, 6.4.6):
everyone else gets a reset code and chooses their own (``python -m app.issue_reset_code``).
"""

from __future__ import annotations

import getpass
import sys

from sqlalchemy import select

from .config import operator_refusal, settings
from .db import SessionLocal, init_db
from .models import StaffUser
from .services import auth, identity

BOOTSTRAP_ONLY = ("In production (or with SET_PASSWORD_BOOTSTRAP_ONLY=1) this command only sets the first Admin's password, while nobody has one. "
                  "Give the person a reset code instead: python -m app.issue_reset_code <user_id>")


def bootstrap_refusal(db, user_id: str) -> str | None:
    """Why the bootstrap-only rule refuses this, or None. Someone with a password already, or anyone but an Admin."""
    if not (settings.set_password_bootstrap_only or settings.medibytes_env == "production"):  # ASVS 6.4.1, 6.4.6
        return None
    person = identity.DIRECTORY.get(user_id)
    anyone = db.scalars(select(StaffUser.id).where(StaffUser.password_hash.is_not(None), StaffUser.is_person.is_(True))).first()
    return BOOTSTRAP_ONLY if anyone is not None or person is None or person.role != "doctor" else None


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Usage: python -m app.set_password <user_id>", file=sys.stderr)
        return 2
    if refusal := operator_refusal(settings):
        print(refusal, file=sys.stderr)
        return 1
    init_db()
    with SessionLocal() as db:
        refusal = bootstrap_refusal(db, argv[0])
    if refusal:
        print(f"{refusal}; nothing was changed.", file=sys.stderr)
        return 1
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
