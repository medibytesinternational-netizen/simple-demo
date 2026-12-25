-- ASVS 6.3.5 / 6.3.7: in-app notices to one staff member about their own sign-in security (services/user_notices.py):
-- a credential change, or failed attempts on their account. Shown to the owner only; the app login reads and writes
-- only its own hospital's rows (forced row-level security) and only INSERT, UPDATE and SELECT are needed.
-- Never a password, code, cookie, IP address or browser detail.
CREATE TABLE user_notices (
  tenant_id    varchar(32) NOT NULL REFERENCES tenants (id),
  id           varchar(64) NOT NULL,
  user_id      varchar(64) NOT NULL,
  kind         varchar(40) NOT NULL CHECK (kind IN ('password_change', 'password_reset', 'password_reset_code_issued',
                                                    'mfa_enrolled', 'mfa_backup_codes_replaced', 'mfa_reset',
                                                    'passkey_registered', 'passkey_removed', 'passkey_blocked_for_review',
                                                    'failed_sign_ins', 'failed_second_step')),
  actor        varchar(16) CHECK (actor IN ('self', 'admin', 'operator')),
  count        integer     NOT NULL DEFAULT 1 CHECK (count >= 1),
  created_at   timestamptz NOT NULL,
  last_at      timestamptz NOT NULL,
  dismissed_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_user_notices_open ON user_notices (tenant_id, user_id, dismissed_at);

ALTER TABLE user_notices ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_notices FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON user_notices
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
