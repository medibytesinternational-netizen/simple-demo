"""Recently viewed patients per staff member (recent_patients), with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0013_recent_patients"
down_revision = "0012_stored_files_objects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0013_recent_patients.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS recent_patients CASCADE;")
