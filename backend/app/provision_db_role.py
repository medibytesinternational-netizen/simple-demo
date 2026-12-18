"""Create or reset the application's PostgreSQL login: ``python -m app.provision_db_role medibytes_app`` (from backend/).

Run it with MIGRATION_DATABASE_URL set to a login that can create roles and grant on the tables (a
superuser, or the owner `medibytes_migrator` given CREATEROLE). The password is read from the terminal
without echo, never from the command line or a file; the deployment administrator generates and keeps it.
The default login has no DELETE (production). Add --allow-delete only for a demo database that resets itself
(for example `medibytes_app_demo`). See app/db_roles.py.
"""

from __future__ import annotations

import getpass
import sys

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from .config import settings
from .db_roles import provision_app_role


def main(argv: list[str]) -> int:
    allow_delete = "--allow-delete" in argv
    names = [a for a in argv if a != "--allow-delete"]
    if len(names) != 1:
        print("Usage: python -m app.provision_db_role <role> [--allow-delete]", file=sys.stderr)
        return 2
    if not settings.migration_database_url:
        print("Set MIGRATION_DATABASE_URL to the owner login first; nothing was changed.", file=sys.stderr)
        return 1
    password = getpass.getpass("Password for the new login: ")
    if password != getpass.getpass("Repeat it: "):
        print("The two passwords differ; nothing was changed.", file=sys.stderr)
        return 1
    engine = create_engine(settings.migration_database_url, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            provision_app_role(connection, names[0], password, allow_delete=allow_delete)
    except ValueError as exc:
        print(f"{exc}; nothing was changed.", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(f"Login {names[0]} is ready. Run this again after a migration adds a table.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
