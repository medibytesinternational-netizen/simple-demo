"""Authentication Phase 3 D: passkey credentials, challenges and shared-computer exceptions, with tenant row-level
security; sessions may record a passkey sign-in and end because a passkey was removed."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0016_passkeys"
down_revision = "0015_sessions_phase3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0016_passkeys.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
DROP TABLE IF EXISTS passkey_exceptions CASCADE;
DROP TABLE IF EXISTS passkey_challenges CASCADE;
DROP TABLE IF EXISTS passkey_credentials CASCADE;
-- NOT VALID: sessions already signed in with a passkey or ended by a removal stay as they are (row-level security
-- hides them from an UPDATE here).
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_auth_method_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_auth_method_check
  CHECK (auth_method IN ('password', 'password_totp', 'password_backup_code', 'local_demo')) NOT VALID;
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset', 'role_change',
                            'signed_out_elsewhere')) NOT VALID;
""")
