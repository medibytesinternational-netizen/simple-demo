"""Signed-in sessions (user_sessions), revocable on the server, with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0009_user_sessions"
down_revision = "0008_stored_files"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0009_user_sessions.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS user_sessions CASCADE;")
