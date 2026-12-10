import logging
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import clock
from .config import settings


def utcnow() -> datetime:
    return clock.now()


class Base(DeclarativeBase):
    pass


engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


EXTRA_COLUMNS: dict[str, dict[str, str]] = {}


def register_columns(table: str, columns: dict[str, str]) -> None:
    """Ask for columns to be added to an existing table when the database is opened."""
    EXTRA_COLUMNS.setdefault(table, {}).update(columns)


def _ensure_sqlite_columns() -> None:
    """Apply the small additive migrations needed by the demo database.

    The project intentionally has no migration framework. These ALTERs keep an
    existing rehearsal database usable when new task lifecycle columns are added.
    """
    if not settings.database_url.startswith("sqlite"):
        return
    additions = {
        "tasks": {
            "assigned_to": "VARCHAR",
            "assigned_at": "DATETIME",
            "assigned_by": "VARCHAR",
            "acknowledged_at": "DATETIME",
            "acknowledged_by": "VARCHAR",
            "escalation_level": "INTEGER DEFAULT 0",
            "escalated_at": "DATETIME",
            "escalation_reason": "TEXT",
            "category": "VARCHAR DEFAULT 'general'",
            "assignee_role": "VARCHAR",
            "queue_rank": "INTEGER DEFAULT 0",
            "completion_event_id": "VARCHAR",
        },
        "bill_line_items": {
            "expected_amount": "FLOAT",
        },
        "investigation_requests": {
            "source_event_id": "VARCHAR",
        },
        "transcription_jobs": {
            "delivery_next_attempt_at": "DATETIME",
            "feature": "VARCHAR DEFAULT 'F1'",
            "role": "VARCHAR",
            "intake_id": "VARCHAR",
            "note_content": "TEXT",
            "needs_review": "TEXT",
            "raw_response": "TEXT",
            "draft_id": "VARCHAR",
        },
        "alerts": {
            "dismissal_category": "VARCHAR",
            "resolution": "TEXT",
        },
    }
    for table, columns in EXTRA_COLUMNS.items():
        additions.setdefault(table, {}).update(columns)
    with engine.begin() as connection:
        for table, columns in additions.items():
            rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            existing = {row[1] for row in rows}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    from . import models, models_ext  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    _ensure_unique_mrn()


def _ensure_unique_mrn() -> None:
    """P-03: two registrations at the same moment must not share a medical record number. Added as an index,
    so existing databases get it without a migration; if one already holds duplicates, nothing is changed
    and the duplicates are reported instead of being touched."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_patients_mrn ON patients (mrn)"))
    except IntegrityError as exc:  # class name only: the driver's text can quote the duplicated MRN
        logging.getLogger("medibytes.db").warning(
            "Medical record numbers are not unique in this database, so the unique index was not added: %s",
            type(exc).__name__)
    except (OperationalError, ProgrammingError) as exc:  # e.g. a locked database: not a duplicate, say what it was
        logging.getLogger("medibytes.db").warning(
            "The unique medical record number index could not be created; startup continues without it: %s: %s",
            type(exc).__name__, exc.orig or exc)
