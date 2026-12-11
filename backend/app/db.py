from datetime import datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import JSON as SQLJSON
from sqlalchemy import Column, DateTime as SQLDateTime, String, Text, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

from . import clock
from .config import settings
from .dates import HOSPITAL_TIMEZONE


def utcnow() -> datetime:
    return clock.now()


class Base(DeclarativeBase):
    # PostgreSQL uses tenant-scoped composite identities. SQLite remains on its current
    # schema during the transition and keeps the existing single-column keys.
    if settings.database_url.startswith("postgresql+psycopg://"):
        tenant_id = Column(String(32), primary_key=True, default=lambda: settings.tenant_id)


@event.listens_for(Base, "init", propagate=True)
def _set_default_tenant(target, args, kwargs) -> None:
    if settings.database_url.startswith("postgresql+psycopg://") and hasattr(target, "tenant_id"):
        kwargs.setdefault("tenant_id", settings.tenant_id)


JSONType = SQLJSON().with_variant(JSONB(), "postgresql")
RawJSONType = SQLJSON()
TextArrayType = ARRAY(Text()).with_variant(SQLJSON(), "sqlite")


class ClinicalDateTime(TypeDecorator):
    """Store an instant in PostgreSQL and present it in hospital wall time.

    The app's naive datetimes are hospital wall times (dates.HOSPITAL_TIMEZONE, which the frontend
    also uses), so that zone, and no separate setting, decides what instant a naive value is.
    """

    impl = SQLDateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name != "postgresql":
            return value
        if value.tzinfo is None:
            return value.replace(tzinfo=HOSPITAL_TIMEZONE)
        return value.astimezone(HOSPITAL_TIMEZONE)

    def process_result_value(self, value, dialect):
        if value is None or dialect.name != "postgresql" or value.tzinfo is None:
            return value
        return value.astimezone(HOSPITAL_TIMEZONE).replace(tzinfo=None)


DateTimeType = ClinicalDateTime()


class RelativeFilePath(TypeDecorator):
    """Store file keys relative to UPLOADS_DIR in the clinical PostgreSQL schema. The value read back is
    the key itself: file contents live in stored_files (services/file_store.py), not on disk."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return None if dialect.name == "postgresql" and settings.clinical_pg_schema else value
        if dialect.name != "postgresql" or not settings.clinical_pg_schema:
            return value
        candidate = Path(value)
        uploads_root = settings.uploads_dir.resolve()
        # Resolve relative values too: with a relative UPLOADS_DIR the app builds paths like
        # "uploads/x.pdf", which must be stored as "x.pdf" or they read back doubled.
        resolved = candidate.resolve(strict=False)
        if resolved.is_relative_to(uploads_root):
            candidate = resolved.relative_to(uploads_root)
        elif candidate.is_absolute():
            raise ValueError("Uploaded file path must stay inside UPLOADS_DIR")
        # Otherwise it is already relative to UPLOADS_DIR (for example a value read back and saved again).
        relative = PurePosixPath(candidate.as_posix())
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise ValueError("Uploaded file path must be a safe relative path")
        return relative.as_posix()



RelativeFilePathType = RelativeFilePath()


class TenantSession(Session):
    def get(self, entity, ident, **kwargs):
        """Keep existing id-only call sites working for the configured single tenant."""
        if settings.database_url.startswith("postgresql+psycopg://") and not isinstance(ident, (tuple, list, dict)):
            from sqlalchemy import inspect

            mapper = inspect(entity)
            if len(mapper.primary_key) == 2 and any(column.name == "tenant_id" for column in mapper.primary_key):
                ident = tuple(
                    settings.tenant_id if column.name == "tenant_id" else ident
                    for column in mapper.primary_key
                )
        return super().get(entity, ident, **kwargs)


_is_sqlite = settings.database_url.startswith("sqlite")
_engine_options = {
    "connect_args": {"check_same_thread": False} if _is_sqlite else {},
    "pool_pre_ping": not _is_sqlite,
}
if settings.database_url.startswith("postgresql+psycopg://"):
    _engine_options.update(
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=30,
    )

engine = create_engine(settings.database_url, **_engine_options)
SessionLocal = sessionmaker(
    bind=engine, class_=TenantSession, autoflush=False, autocommit=False, expire_on_commit=False
)


@event.listens_for(TenantSession, "after_begin")
def _set_local_tenant(session, transaction, connection) -> None:
    if settings.clinical_pg_schema and connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": settings.tenant_id},
        )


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

    if settings.clinical_pg_schema:
        from .db_migrations import upgrade_clinical_schema
        from .services import identity

        # Every worker runs this at startup. A session-level advisory lock, held on its own connection,
        # makes them take turns: the first migrates and seeds, the rest then find nothing to do.
        with engine.connect() as lock:
            lock.execute(text("SELECT pg_advisory_lock(hashtext('medibytes.init_db'))"))
            try:
                upgrade_clinical_schema()
                with engine.begin() as connection:
                    connection.execute(
                        text("""
                            INSERT INTO tenants (id, name, timezone, environment)
                            VALUES (:tenant_id, 'MediBytes Demo Hospital', :timezone, 'demo')
                            ON CONFLICT (id) DO NOTHING
                        """),
                        {"tenant_id": settings.tenant_id, "timezone": HOSPITAL_TIMEZONE.key},
                    )
                identity.seed_database_users()
                _import_uploaded_files()
            finally:
                lock.execute(text("SELECT pg_advisory_unlock(hashtext('medibytes.init_db'))"))
        identity.load_database_users()
        return

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    _import_uploaded_files()


def _import_uploaded_files() -> None:
    """Files used to live under UPLOADS_DIR; copy any still there into the database (see file_store)."""
    from .services import file_store

    with SessionLocal() as db:
        file_store.import_uploads_dir(db)
