"""D-AZ-05: the hospital's MFA log-period deadline, fixed at the first production start, with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0020_security_rollout"
down_revision = "0019_user_notices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0020_security_rollout.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS security_rollout CASCADE; DROP FUNCTION IF EXISTS security_rollout_fixed();")
