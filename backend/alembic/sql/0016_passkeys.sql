-- ─────────────────────────────────────────────────────────────── passkeys, Phase 3 D
-- Passkeys (WebAuthn) as a second sign-in factor after the password (services/passkeys.py). Only public data is
-- stored: the credential id, the COSE public key and the signature counter; never a private key. The production
-- login has no DELETE, so a removed passkey or a used challenge is marked, never removed.

-- One row per passkey. status: active; review (blocked: its signature counter went backwards); removed.
CREATE TABLE passkey_credentials (
  tenant_id      varchar(32) NOT NULL REFERENCES tenants (id),
  id             varchar(32) NOT NULL,
  user_id        varchar(64) NOT NULL,
  credential_id  bytea       NOT NULL CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  public_key     bytea       NOT NULL CHECK (octet_length(public_key) BETWEEN 1 AND 4096),
  sign_count     bigint      NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  transports     text,
  attachment     varchar(16) NOT NULL CHECK (attachment IN ('platform', 'cross-platform')),
  aaguid         varchar(36),
  name           varchar(64) NOT NULL,
  status         varchar(8)  NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'review', 'removed')),
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_used_at   timestamptz,
  flagged_at     timestamptz,
  removed_at     timestamptz,
  removed_reason varchar(16) CHECK (removed_reason IN ('user', 'mfa_reset', 'policy')),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, credential_id),  -- one passkey can never belong to two people
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK ((status = 'removed') = (removed_at IS NOT NULL)),
  CHECK ((removed_at IS NULL) = (removed_reason IS NULL)),
  CHECK (status <> 'review' OR flagged_at IS NOT NULL)
);
CREATE INDEX ix_passkey_credentials_user ON passkey_credentials (tenant_id, user_id) WHERE status <> 'removed';

-- A challenge: 32 random bytes for one person and one purpose, five minutes, used once (used_at set before verifying).
CREATE TABLE passkey_challenges (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  id         varchar(32) NOT NULL,
  user_id    varchar(64) NOT NULL,
  purpose    varchar(8)  NOT NULL CHECK (purpose IN ('register', 'sign_in')),
  challenge  bytea       NOT NULL CHECK (octet_length(challenge) = 32),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at)
);
CREATE INDEX ix_passkey_challenges_user ON passkey_challenges (tenant_id, user_id) WHERE used_at IS NULL;

-- A recorded exception for passkeys stored in the person's own computer (never a shared ward PC): both approvers by
-- name, who must differ, and the reason. Set only by the operator command `python -m app.passkey_exception`.
CREATE TABLE passkey_exceptions (
  tenant_id           varchar(32)  NOT NULL REFERENCES tenants (id),
  user_id             varchar(64)  NOT NULL,
  allowed             boolean      NOT NULL DEFAULT false,
  it_approver         varchar(128),
  department_approver varchar(128),
  reason              text,
  recorded_at         timestamptz  NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (NOT allowed OR (it_approver IS NOT NULL AND department_approver IS NOT NULL AND reason IS NOT NULL
                         AND lower(it_approver) <> lower(department_approver)))
);

-- Sessions record a passkey sign-in, and removing a passkey ends the person's other sessions.
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_auth_method_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_auth_method_check
  CHECK (auth_method IN ('password', 'password_totp', 'password_backup_code', 'password_passkey', 'local_demo'));
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset', 'role_change',
                            'signed_out_elsewhere', 'passkey_removed'));

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE passkey_credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE passkey_credentials FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON passkey_credentials
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE passkey_challenges ENABLE ROW LEVEL SECURITY;
ALTER TABLE passkey_challenges FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON passkey_challenges
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE passkey_exceptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE passkey_exceptions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON passkey_exceptions
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
