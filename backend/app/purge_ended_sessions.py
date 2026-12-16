"""Delete sign-in sessions that ended more than a week ago: ``python -m app.purge_ended_sessions`` (from backend/).

The production application login has no DELETE permission, so the app cannot remove its own ended
sessions (they are already invalid: expired or revoked). Run this now and then as the owner login,
set in MIGRATION_DATABASE_URL.
"""

from __future__ import annotations

import sys

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from .config import settings
from .services import auth


def main(argv: list[str]) -> int:
    if argv:
        print("Usage: python -m app.purge_ended_sessions", file=sys.stderr)
        return 2
    if not settings.migration_database_url:
        print("Set MIGRATION_DATABASE_URL to the owner login first; nothing was changed.", file=sys.stderr)
        return 1
    engine = create_engine(settings.migration_database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
            removed = auth.delete_ended_sessions(db)
    finally:
        engine.dispose()
    print(f"Removed {removed} ended session(s) of hospital {settings.tenant_id}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
