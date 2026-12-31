"""Authentication Phase 2: authenticator factors, backup codes, password reset codes, shared sign-in throttle,
re-authentication time on sessions, with tenant row-level security."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0014_auth_phase2"
down_revision = "0013_recent_patients"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0014_auth_phase2.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
DROP TABLE IF EXISTS login_throttle CASCADE;
DROP TABLE IF EXISTS password_reset_codes CASCADE;
DROP TABLE IF EXISTS mfa_backup_codes CASCADE;
DROP TABLE IF EXISTS mfa_factors CASCADE;
ALTER TABLE user_sessions DROP COLUMN IF EXISTS reauth_at;
-- NOT VALID: rows already ended as 'mfa_reset' stay as they are (row-level security hides them from an UPDATE here).
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated')) NOT VALID;
""")
