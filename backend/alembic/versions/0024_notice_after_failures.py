"""ASVS 6.3.5: allow the signed_in_after_failures notice kind."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0024_notice_after_failures"
down_revision = "0023_task_assigned_user"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0024_notice_after_failures.sql")


def downgrade() -> None:
    # The older check cannot hold the new kind: those notices are removed first, in every hospital. FORCE row-level
    # security hides every row from the owner login, so it is lifted for the delete and restored in the same transaction.
    execute_sql(op.get_bind(), """
        ALTER TABLE user_notices NO FORCE ROW LEVEL SECURITY;
        DELETE FROM user_notices WHERE kind = 'signed_in_after_failures';
        ALTER TABLE user_notices FORCE ROW LEVEL SECURITY;
        ALTER TABLE user_notices DROP CONSTRAINT user_notices_kind_check;
        ALTER TABLE user_notices ADD CONSTRAINT user_notices_kind_check
          CHECK (kind IN ('password_change', 'password_reset', 'password_reset_code_issued',
                          'mfa_enrolled', 'mfa_backup_codes_replaced', 'mfa_reset',
                          'passkey_registered', 'passkey_removed', 'passkey_blocked_for_review',
                          'failed_sign_ins', 'failed_second_step'));
    """)
