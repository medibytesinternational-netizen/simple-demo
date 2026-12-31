import logging
import re
from datetime import datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import JSON as SQLJSON
from sqlalchemy import Column, DateTime as SQLDateTime, String, Text, create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool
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

# hide_parameters: a database error logged with its query never carries the values (names, notes) it was given.
engine = create_engine(settings.database_url, hide_parameters=True, **_engine_options)
SessionLocal = sessionmaker(
    bind=engine, class_=TenantSession, autoflush=False, autocommit=False, expire_on_commit=False
)


def current_tenant_id() -> str:
    """The hospital this process serves: the one the session sets as app.tenant_id and every repository names."""
    return settings.tenant_id


@event.listens_for(TenantSession, "after_begin")
def _set_local_tenant(session, transaction, connection) -> None:
    if settings.clinical_pg_schema and connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": settings.tenant_id},
        )


_LOCKING = re.compile(r"\bFOR\s+(NO\s+KEY\s+)?(UPDATE|SHARE)\b|ADVISORY")


@event.listens_for(Engine, "before_cursor_execute")
def _note_write(conn, cursor, statement, parameters, context, executemany) -> None:
    """Remember that this transaction has done more than read (a write, or a lock that must be kept)."""
    upper = statement.lstrip()[:2000].upper()
    if not upper.startswith("SELECT") or _LOCKING.search(upper):
        conn.info["wrote"] = True


@event.listens_for(TenantSession, "after_begin")
def _new_transaction_has_not_written(session, transaction, connection) -> None:
    connection.info["wrote"] = False


def release_if_read_only(db: Session) -> bool:
    """Before a slow call that needs no database (the AI model): if this transaction has only read, end it so
    the pooled connection is free meanwhile; objects stay usable (expire_on_commit is off). A transaction
    that has written, locked or has pending changes is left alone, since ending it would commit or lose work."""
    if not db.in_transaction() or db.new or db.dirty or db.deleted:
        return False
    if db.connection().info.get("wrote", True):
        return False
    db.commit()
    return True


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
            "assigned_user_id": "VARCHAR",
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
        "audit_entries": {"seq": "INTEGER", "prev_hash": "BLOB", "row_hash": "BLOB"},
        "break_glass_access": {"reviewed_by": "VARCHAR", "reviewed_at": "DATETIME"},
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
                # `tenants` is row-secured (migration 0010: a login writes only its own hospital's row); the hospital's
                # row is added by the owner login when one is configured.
                owner = (
                    create_engine(settings.migration_database_url, poolclass=NullPool)
                    if settings.migration_database_url else engine
                )
                try:
                    with owner.begin() as connection:
                        # tenants is row-secured and forced, so even the owner names the hospital it writes
                        connection.execute(text("SELECT set_config('app.tenant_id', :tenant_id, true)"), {"tenant_id": settings.tenant_id})
                        connection.execute(
                            text("""
                                INSERT INTO tenants (id, name, timezone, environment)
                                VALUES (:tenant_id, 'MediBytes Demo Hospital', :timezone, :environment)
                                ON CONFLICT (id) DO NOTHING
                            """),
                            {"tenant_id": settings.tenant_id, "timezone": HOSPITAL_TIMEZONE.key, "environment": wanted_environment()},
                        )
                        stored = connection.execute(text("SELECT environment FROM tenants WHERE id = :id"), {"id": settings.tenant_id}).scalar()
                        conflict = _environment_conflict(stored)
                        if conflict:  # an existing hospital is never flipped; a mismatch stops the start
                            raise RuntimeError("Refusing to start: " + conflict)
                finally:
                    if owner is not engine:
                        owner.dispose()
                _check_database_security()
                if settings.medibytes_env == "production":  # D-AZ-05: fix or read the hospital's MFA deadline
                    from .config import hospital_today
                    from .services import security_rollout

                    with engine.begin() as connection:
                        connection.execute(text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                                           {"tenant_id": settings.tenant_id})
                        security_rollout.establish(connection, settings, hospital_today())
                identity.seed_database_users()
                _import_uploaded_files()
            finally:
                lock.execute(text("SELECT pg_advisory_unlock(hashtext('medibytes.init_db'))"))
        identity.load_database_users()
        return

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    _ensure_sqlite_audit_guard()
    _import_uploaded_files()


def wanted_environment() -> str:
    """What a new hospital's environment is set to: 'production' when MEDIBYTES_ENV says so, else 'demo'."""
    return "production" if settings.medibytes_env == "production" else "demo"


def _environment_conflict(stored: str | None) -> str | None:
    wanted = wanted_environment()
    if stored == wanted:
        return None
    return (f"MEDIBYTES_ENV={settings.medibytes_env or 'unset'} wants an audit environment of {wanted!r}, but the "
            f"database says {stored!r}. Fix the configuration, or (to promote a demo database to production on "
            "purpose) set the environment in the database as the README describes.")


_SQLITE_AUDIT_GUARD = [
    # The environment this database was created for. Deleting audit entries is allowed only when it says 'demo'.
    "CREATE TABLE IF NOT EXISTS audit_guard (environment TEXT NOT NULL)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_audit_seq ON audit_entries (seq) WHERE seq IS NOT NULL",
    "CREATE TRIGGER IF NOT EXISTS trg_audit_no_update BEFORE UPDATE ON audit_entries "
    "BEGIN SELECT RAISE(ABORT, 'audit entries cannot be changed'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_audit_delete_demo_only BEFORE DELETE ON audit_entries "
    "WHEN COALESCE((SELECT environment FROM audit_guard LIMIT 1), '') <> 'demo' "
    "BEGIN SELECT RAISE(ABORT, 'audit entries can be deleted only in a demo database'); END",
    # The marker only ever moves one way, demo to production.
    "CREATE TRIGGER IF NOT EXISTS trg_audit_guard_one_way BEFORE UPDATE ON audit_guard "
    "WHEN NOT (OLD.environment = 'demo' AND NEW.environment = 'production') "
    "BEGIN SELECT RAISE(ABORT, 'the audit environment can only be promoted from demo to production'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_audit_guard_kept BEFORE DELETE ON audit_guard "
    "BEGIN SELECT RAISE(ABORT, 'the audit environment marker cannot be removed'); END",
]


def _ensure_sqlite_audit_guard() -> None:
    """SQLite counterpart of migration 0011: the triggers that keep the audit trail append-only, and the
    environment marker. Refuses to start when MEDIBYTES_ENV and the marker disagree."""
    if not settings.database_url.startswith("sqlite"):
        return
    with engine.begin() as connection:
        for statement in _SQLITE_AUDIT_GUARD:
            connection.exec_driver_sql(statement)
        stored = connection.exec_driver_sql("SELECT environment FROM audit_guard LIMIT 1").scalar()
        if stored is None:
            connection.exec_driver_sql("INSERT INTO audit_guard (environment) VALUES (?)", (wanted_environment(),))
            stored = wanted_environment()
    conflict = _environment_conflict(stored)
    if conflict:
        raise RuntimeError("Refusing to start: " + conflict)


def _check_database_security() -> None:
    """The login the app runs as must be unable to bypass row-level security, and every tenant table must
    be secured; in production it must also be unable to DELETE. In production a failure stops the start;
    elsewhere (tests run as the superuser, demo databases need DELETE) it is logged."""
    from .db_roles import audit_problems, delete_problems, grant_problems, rls_problems, role_problems, rollout_problems

    with engine.connect() as connection:
        problems = role_problems(connection) + rls_problems(connection) + audit_problems(connection) + rollout_problems(connection)
        if settings.medibytes_env == "production":
            problems += delete_problems(connection) + grant_problems(connection)
    if not problems:
        return
    if settings.medibytes_env == "production":
        raise RuntimeError("Refusing to start:\n- " + "\n- ".join(problems))
    logging.getLogger("medibytes.db").warning("Database security: %s", "; ".join(problems))


def _import_uploaded_files() -> None:
    """Files used to live under UPLOADS_DIR; copy any still there into the database (see file_store)."""
    from .services import file_store

    with SessionLocal() as db:
        file_store.import_uploads_dir(db)
