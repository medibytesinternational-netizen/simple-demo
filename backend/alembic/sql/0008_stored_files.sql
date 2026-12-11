-- ─────────────────────────────────────────────────────────────── stored files
-- File contents live in the database, not under UPLOADS_DIR. A file's key is the relative path it
-- used to have there (documents.path and intake_captures.path hold it), so existing paths stay valid.
CREATE TABLE stored_files (
  tenant_id   varchar(32) NOT NULL REFERENCES tenants (id),
  key         text        NOT NULL CHECK (key ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*$' AND key !~ '(^|/)\.+(/|$)'),
  mime        text,
  content     bytea       NOT NULL,
  size_bytes  bigint      NOT NULL CHECK (size_bytes >= 0),
  sha256      char(64)    NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, key),
  CHECK (size_bytes = octet_length(content))
);

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE stored_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE stored_files FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stored_files
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
