"""ASVS 6.3.5 / 6.3.7: in-app sign-in security notices to their owner, with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0019_user_notices"
down_revision = "0018_care_team"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0019_user_notices.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS user_notices CASCADE;")
