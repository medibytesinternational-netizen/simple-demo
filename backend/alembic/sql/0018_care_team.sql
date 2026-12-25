-- Phase 4, task 3: care-team access, log only (services/care_team.py). Assignments, break-glass declarations and
-- would-be denials recorded for the clinical lead's review. Nothing here refuses access yet.
CREATE TABLE care_team_assignments (
  tenant_id  varchar(32)  NOT NULL REFERENCES tenants (id),
  id         varchar(64)  NOT NULL,
  user_id    varchar(64)  NOT NULL,
  scope      varchar(16)  NOT NULL CHECK (scope IN ('patient', 'encounter', 'ward')),
  target     varchar(128) NOT NULL CHECK (length(target) > 0),
  kind       varchar(16)  NOT NULL DEFAULT 'primary' CHECK (kind IN ('primary', 'cross_cover')),
  starts_at  timestamptz  NOT NULL,
  ends_at    timestamptz,
  granted_by varchar(128) NOT NULL CHECK (length(granted_by) > 0),
  reason     text,
  created_at timestamptz  NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (ends_at IS NULL OR ends_at > starts_at)
);
CREATE INDEX ix_care_team_assignments_user ON care_team_assignments (tenant_id, user_id, scope, target);

CREATE TABLE break_glass_access (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  id         varchar(64) NOT NULL,
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  reason     text        NOT NULL CHECK (length(reason) BETWEEN 10 AND 500),
  started_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL CHECK (expires_at > started_at),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_break_glass_access_user ON break_glass_access (tenant_id, user_id, patient_id);

CREATE TABLE care_team_observations (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  first_seen timestamptz NOT NULL,
  last_seen  timestamptz NOT NULL,
  hits       integer     NOT NULL DEFAULT 1 CHECK (hits > 0),
  PRIMARY KEY (tenant_id, user_id, patient_id)
);

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE care_team_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE care_team_assignments FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON care_team_assignments
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE break_glass_access ENABLE ROW LEVEL SECURITY;
ALTER TABLE break_glass_access FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON break_glass_access
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE care_team_observations ENABLE ROW LEVEL SECURITY;
ALTER TABLE care_team_observations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON care_team_observations
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
