"""Authentication Phase 3 (B and A): the role and sign-in method on each session, and the role_change and
signed_out_elsewhere reasons a session can end."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0015_sessions_phase3"
down_revision = "0014_auth_phase2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0015_sessions_phase3.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
ALTER TABLE user_sessions DROP COLUMN IF EXISTS auth_method;
ALTER TABLE user_sessions DROP COLUMN IF EXISTS role;
-- NOT VALID: rows already ended as 'role_change' or 'signed_out_elsewhere' stay as they are.
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset')) NOT VALID;
""")
