"""File contents in the database (stored_files), with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0008_stored_files"
down_revision = "0007_views"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0008_stored_files.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS stored_files CASCADE;")
