"""Helpers for the reviewed PostgreSQL schema migrations."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection


_BACKEND_DIR = Path(__file__).resolve().parents[1]


def upgrade_clinical_schema() -> None:
    """Apply the clinical schema through Alembic from the backend directory."""
    config = Config(str(_BACKEND_DIR / "alembic.ini"))
    config.attributes["configure_logger"] = False  # keep the app's logging; see alembic/env.py
    command.upgrade(config, "head")


def execute_sql_asset(connection: Connection, filename: str) -> None:
    """Execute one frozen multi-statement migration asset with psycopg's simple protocol."""
    if Path(filename).name != filename or not filename.endswith(".sql"):
        raise ValueError("Migration assets must be a simple .sql filename")
    path = _BACKEND_DIR / "alembic" / "sql" / filename
    sql = path.read_text(encoding="utf-8")
    psycopg_connection = connection.connection.driver_connection
    with psycopg_connection.cursor() as cursor:
        cursor.execute(sql, prepare=False)


def execute_sql(connection: Connection, sql: str) -> None:
    """Run a short migration command, including PostgreSQL DO blocks."""
    psycopg_connection = connection.connection.driver_connection
    with psycopg_connection.cursor() as cursor:
        cursor.execute(sql, prepare=False)
