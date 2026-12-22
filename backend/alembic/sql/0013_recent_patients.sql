-- ─────────────────────────────────────────────────────────────── recently viewed patients
-- One row per staff member and patient they opened; viewed_at moves forward on each view. IDs and a time only.
-- Rows are never trimmed (the production login has no DELETE): the app reads the newest 20.
CREATE TABLE recent_patients (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  viewed_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id, patient_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_recent_patients_user ON recent_patients (tenant_id, user_id, viewed_at DESC);

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE recent_patients ENABLE ROW LEVEL SECURITY;
ALTER TABLE recent_patients FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON recent_patients
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
