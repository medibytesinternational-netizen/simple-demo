"""Phase 4, task 1: counters for suspicious-login alerts (log only), with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0017_security_alerts"
down_revision = "0016_passkeys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0017_security_alerts.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), "DROP TABLE IF EXISTS security_alert_counters CASCADE;")
