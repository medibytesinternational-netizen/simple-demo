"""Serialise two requests that change the same record (AUD-09)."""

from __future__ import annotations

from sqlalchemy import inspect, update
from sqlalchemy.orm import Session


def lock_row(db: Session, row) -> None:
    """Take the row's lock, then re-read it, so the check made next sees what a request ahead of us committed.

    Without this, two requests (a double-click, a retry) both read the old status, both pass the check and both
    write. The lock is held until this request commits or rolls back, so keep slow work (a model call, a network
    request) before it. A no-op UPDATE takes the lock on PostgreSQL (row lock) and on SQLite (its one write lock).
    """
    columns = inspect(type(row)).primary_key
    keys = inspect(row).identity
    db.execute(
        update(type(row))
        .where(*[column == value for column, value in zip(columns, keys)])
        .values({columns[0]: columns[0]})
        .execution_options(synchronize_session=False)
    )
    db.refresh(row)
