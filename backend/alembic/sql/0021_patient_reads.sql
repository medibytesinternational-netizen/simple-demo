-- Authorization Phase 5 (AZ-05, AZ-06; decisions D-AZ-09 and D-AZ-15).
-- patient_reads: who opened which patient's record, through which route, to the minute, and under which break-glass
-- declaration. Append-only for the application login (SELECT and INSERT, db_roles.FIXED_TABLES). No IP address or
-- User-Agent. Nothing deletes these rows until the hospital approves a retention period.
CREATE TABLE patient_reads (
  tenant_id      varchar(32)  NOT NULL REFERENCES tenants (id),
  user_id        varchar(64)  NOT NULL,
  patient_id     varchar(64)  NOT NULL,
  route          varchar(200) NOT NULL CHECK (length(route) > 0),
  read_at        timestamptz  NOT NULL CHECK (read_at = date_trunc('minute', read_at)),
  break_glass_id varchar(64)  NOT NULL DEFAULT '',  -- '' outside break-glass; a read under one gets its own row
  PRIMARY KEY (tenant_id, user_id, patient_id, route, read_at, break_glass_id)
);
CREATE INDEX ix_patient_reads_patient ON patient_reads (tenant_id, patient_id, read_at);
CREATE INDEX ix_patient_reads_break_glass ON patient_reads (tenant_id, break_glass_id) WHERE break_glass_id <> '';

ALTER TABLE patient_reads ENABLE ROW LEVEL SECURITY;
ALTER TABLE patient_reads FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON patient_reads
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

-- The Admin's after-the-fact review of each break-glass declaration (D-AZ-15: within 24 hours).
ALTER TABLE break_glass_access ADD COLUMN reviewed_by varchar(64);
ALTER TABLE break_glass_access ADD COLUMN reviewed_at timestamptz;
ALTER TABLE break_glass_access ADD CONSTRAINT break_glass_reviewed_together
  CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL));
