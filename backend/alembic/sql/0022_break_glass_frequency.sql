-- AZ-05: the break-glass frequency alert (services/security_alerts.py) counts declarations per person in
-- security_alert_counters. Allow its two rule names; the rule itself stays off until a threshold is agreed.
ALTER TABLE security_alert_counters DROP CONSTRAINT security_alert_counters_rule_check;
ALTER TABLE security_alert_counters ADD CONSTRAINT security_alert_counters_rule_check
  CHECK (rule IN ('sign_in_failed', 'mfa_failed', 'account_failures', 'mfa_failures', 'password_spraying',
                  'break_glass_declared', 'break_glass_frequency'));
