-- ─────────────────────────────────────────────────────────────── signed-in sessions
-- One row per signed-in browser. The cookie carries a random 256-bit id; only its SHA-256 is stored.
-- Logout, a password change or deactivating the user revokes the row, so a copied cookie stops working.
-- No IP address or user agent is kept.
CREATE TABLE user_sessions (
  tenant_id      varchar(32) NOT NULL REFERENCES tenants (id),
  id_hash        bytea       NOT NULL CHECK (octet_length(id_hash) = 32),
  user_id        varchar(64) NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at   timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz NOT NULL,
  revoked_at     timestamptz,
  revoked_reason text        CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated')),
  PRIMARY KEY (tenant_id, id_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at),
  CHECK ((revoked_at IS NULL) = (revoked_reason IS NULL))
);
CREATE INDEX ix_user_sessions_user ON user_sessions (tenant_id, user_id) WHERE revoked_at IS NULL;

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON user_sessions
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
