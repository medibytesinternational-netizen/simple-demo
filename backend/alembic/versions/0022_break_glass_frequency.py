"""AZ-05: allow the break-glass frequency alert's counter rules."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0022_break_glass_frequency"
down_revision = "0021_patient_reads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0022_break_glass_frequency.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DELETE FROM security_alert_counters WHERE rule IN ('break_glass_declared', 'break_glass_frequency');
        ALTER TABLE security_alert_counters DROP CONSTRAINT security_alert_counters_rule_check;
        ALTER TABLE security_alert_counters ADD CONSTRAINT security_alert_counters_rule_check
          CHECK (rule IN ('sign_in_failed', 'mfa_failed', 'account_failures', 'mfa_failures', 'password_spraying'));
    """)
