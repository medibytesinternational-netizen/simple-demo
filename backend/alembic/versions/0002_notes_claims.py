"""Signed notes and searchable claims."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0002_notes_claims"
down_revision = "0001_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0002_notes_claims.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS note_claims, notes CASCADE;")
