-- D-AZ-05 (2026-12-29): the hospital's MFA log-period deadline (services/security_rollout.py), written once at the
-- first production start. Fixed afterwards: the application login gets SELECT and INSERT only (db_roles), and the
-- trigger below refuses UPDATE, DELETE and TRUNCATE for every login, the owner included. Only a reviewed migration,
-- run by the technical lead with the owner login, may change it: it disables the trigger, changes the row and enables
-- the trigger again in one transaction (docs/operations/mfa-and-notices-rollout.md).
CREATE TABLE security_rollout (
  tenant_id      varchar(32) NOT NULL REFERENCES tenants (id),
  mfa_log_until  date        NOT NULL,
  established_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id)
);

ALTER TABLE security_rollout ENABLE ROW LEVEL SECURITY;
ALTER TABLE security_rollout FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON security_rollout
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE OR REPLACE FUNCTION security_rollout_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'the MFA rollout deadline is fixed: change it only by a reviewed migration'
    USING ERRCODE = 'integrity_constraint_violation';
END $$;
CREATE TRIGGER trg_security_rollout_fixed BEFORE UPDATE OR DELETE ON security_rollout
  FOR EACH ROW EXECUTE FUNCTION security_rollout_fixed();
CREATE TRIGGER trg_security_rollout_no_truncate BEFORE TRUNCATE ON security_rollout
  FOR EACH STATEMENT EXECUTE FUNCTION security_rollout_fixed();
