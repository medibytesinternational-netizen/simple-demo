-- ─────────────────────────────────────────────────────────────── authentication, Phase 2
-- Authenticator-app factors and backup codes, Admin-issued password reset codes, the shared sign-in throttle,
-- and the time a session last re-entered its password. No secret is stored in the clear: the seed is AES-256-GCM
-- ciphertext (key in the environment only), codes are SHA-256 hashes, throttle keys are keyed hashes of the name.
-- The production login has no DELETE, so a used or reset row is marked, never removed.

-- One authenticator app per person. A reset clears the seed and keeps the row.
CREATE TABLE mfa_factors (
  tenant_id    varchar(32) NOT NULL REFERENCES tenants (id),
  user_id      varchar(64) NOT NULL,
  secret_enc   bytea,
  key_id       varchar(32),
  last_step    bigint,                 -- the last 30-second step accepted: a code is never accepted twice
  confirmed_at timestamptz,
  PRIMARY KEY (tenant_id, user_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK ((secret_enc IS NULL) = (key_id IS NULL)),
  CHECK (confirmed_at IS NULL OR secret_enc IS NOT NULL)
);

-- Ten single-use codes per person, SHA-256 of 80 random bits each; used_at also marks codes replaced by new ones.
CREATE TABLE mfa_backup_codes (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  code_hash  bytea       NOT NULL CHECK (octet_length(code_hash) = 32),
  user_id    varchar(64) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, code_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_mfa_backup_codes_user ON mfa_backup_codes (tenant_id, user_id) WHERE used_at IS NULL;

-- A one-time code an Admin hands over in person: SHA-256 of 32 random bytes, 15 minutes, single use.
CREATE TABLE password_reset_codes (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  code_hash  bytea       NOT NULL CHECK (octet_length(code_hash) = 32),
  user_id    varchar(64) NOT NULL,
  issued_by  varchar(64) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, code_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at)
);
CREATE INDEX ix_password_reset_codes_user ON password_reset_codes (tenant_id, user_id) WHERE used_at IS NULL;

-- Sign-in failure counters shared by every worker (services/login_limits.py). Times are Unix seconds.
CREATE TABLE login_throttle (
  tenant_id    varchar(32)      NOT NULL REFERENCES tenants (id),
  kind         varchar(8)       NOT NULL CHECK (kind IN ('account', 'device')),
  key_hash     bytea            NOT NULL CHECK (octet_length(key_hash) = 32),
  failures     integer          NOT NULL DEFAULT 0 CHECK (failures >= 0),
  last_failure double precision NOT NULL DEFAULT 0,
  locked_until double precision NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id, kind, key_hash)
);

-- Re-entering the password unlocks high-risk Admin actions for five minutes, for this session only.
ALTER TABLE user_sessions ADD COLUMN reauth_at timestamptz;
-- An operator's authenticator reset ends every session of that person.
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset'));

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE mfa_factors ENABLE ROW LEVEL SECURITY;
ALTER TABLE mfa_factors FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON mfa_factors
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE mfa_backup_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE mfa_backup_codes FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON mfa_backup_codes
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE password_reset_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE password_reset_codes FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON password_reset_codes
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE login_throttle ENABLE ROW LEVEL SECURITY;
ALTER TABLE login_throttle FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON login_throttle
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
