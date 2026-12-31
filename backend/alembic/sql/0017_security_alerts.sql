-- Phase 4, task 1: suspicious-login detection, log only (services/security_alerts.py). Failure counts and alert
-- claims shared by every worker. subject: a typed name's keyed fingerprint, an account id, or '*' (hospital-wide).
-- Times are Unix seconds. Never a typed name, password or code. Only INSERT, UPDATE and SELECT are needed.
CREATE TABLE security_alert_counters (
  tenant_id     varchar(32)      NOT NULL REFERENCES tenants (id),
  rule          varchar(32)      NOT NULL CHECK (rule IN ('sign_in_failed', 'mfa_failed', 'account_failures',
                                                         'mfa_failures', 'password_spraying')),
  subject       varchar(64)      NOT NULL,
  window_start  double precision NOT NULL DEFAULT 0,
  failures      integer          NOT NULL DEFAULT 0 CHECK (failures >= 0),
  last_at       double precision NOT NULL DEFAULT 0,
  last_alert_at double precision NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id, rule, subject)
);
-- The spraying rule counts the names that failed recently.
CREATE INDEX ix_security_alert_counters_recent ON security_alert_counters (tenant_id, rule, last_at);

-- 0006 enabled row-level security only on the tables that existed then.
ALTER TABLE security_alert_counters ENABLE ROW LEVEL SECURITY;
ALTER TABLE security_alert_counters FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON security_alert_counters
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
