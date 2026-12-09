"""Operator CLI for staff accounts (SEC-01). Run from backend/:

    python -m app.scripts.users add <username> "<display name>" <role>   (asks for the password)
    python -m app.scripts.users set-password <username>                   (asks for the new password)
    python -m app.scripts.users disable <username>
    python -m app.scripts.users enable <username>
    python -m app.scripts.users list

Roles: doctor (Admin), senior_doctor, junior_doctor, nurse. Passwords are typed at a hidden prompt, never
passed as arguments, printed or logged. set-password and disable sign the user out everywhere.
"""

from __future__ import annotations

import argparse
import getpass
import secrets
import sys

from sqlalchemy import select

from .. import clock
from ..db import SessionLocal, init_db
from ..models import UserAccount
from ..services import auth, identity
from ..services.timeline import add_audit

OPERATOR = identity.User("sys_operator", "Operator CLI", "system", "/")


def _password(prompt=getpass.getpass) -> str:
    first = prompt("Password: ")
    auth.check_password_rules(first)
    if prompt("Repeat password: ") != first:
        raise ValueError("The passwords do not match")
    return first


def _account(db, username: str) -> UserAccount:
    account = db.scalar(select(UserAccount).where(UserAccount.username == username.strip().lower()))
    if account is None:
        raise ValueError(f"No account {username!r}")
    return account


def run(argv: list[str], prompt=getpass.getpass, out=print) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.users")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("username")
    add.add_argument("display_name")
    add.add_argument("role", choices=auth.ROLES)
    for name in ("set-password", "disable", "enable"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list")
    args = parser.parse_args(argv)

    init_db()
    tokens = identity.set_context(OPERATOR, None)
    try:
        with SessionLocal() as db:
            now = clock.real_utcnow()
            if args.command == "list":
                for a in db.scalars(select(UserAccount).order_by(UserAccount.username)):
                    out(f"{a.username}\t{a.role}\t{'disabled' if a.disabled else 'active'}\t{a.display_name}")
                return
            if args.command == "add":
                username = args.username.strip().lower()
                if not username or db.scalar(select(UserAccount).where(UserAccount.username == username)):
                    raise ValueError(f"Account {username!r} already exists")
                account = UserAccount(id=f"u_{secrets.token_hex(6)}", username=username,
                                      display_name=args.display_name.strip(), role=args.role,
                                      password_hash=auth.hash_password(_password(prompt)), disabled=False,
                                      created_at=now, updated_at=now)
                db.add(account)
            else:
                account = _account(db, args.username)
                if args.command == "set-password":
                    account.password_hash = auth.hash_password(_password(prompt))
                account.disabled = {"disable": True, "enable": False}.get(args.command, account.disabled)
                account.updated_at = now
                if args.command in {"set-password", "disable"}:
                    auth.end_all_sessions(db, account.id)
            add_audit(db, f"account_{args.command.replace('-', '_')}", "user", account.id, actor_type="system",
                      actor_name=OPERATOR.name, after={"username": account.username, "role": account.role,
                                                       "disabled": account.disabled})
            db.commit()
            out(f"{args.command}: {account.username} ({account.role}) done")
    finally:
        identity.reset_context(tokens)


def main() -> int:
    try:
        run(sys.argv[1:])
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
