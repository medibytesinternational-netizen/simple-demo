-- Authentication Phase 3 (B and A): the role each session was granted, so a role change ends it on the next request
-- (services/auth.py session_user_id), and how it was signed into, for the "Your sessions" panel. Still no IP address,
-- user agent or device identifier. Two new reasons a session can end: role_change, signed_out_elsewhere.
ALTER TABLE user_sessions ADD COLUMN role varchar(32)
  CONSTRAINT user_sessions_role_check CHECK (role IN ('doctor', 'senior_doctor', 'junior_doctor', 'nurse'));
ALTER TABLE user_sessions ADD COLUMN auth_method text
  CONSTRAINT user_sessions_auth_method_check
  CHECK (auth_method IN ('password', 'password_totp', 'password_backup_code', 'local_demo'));
ALTER TABLE user_sessions DROP CONSTRAINT user_sessions_revoked_reason_check;
ALTER TABLE user_sessions ADD CONSTRAINT user_sessions_revoked_reason_check
  CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset', 'role_change', 'signed_out_elsewhere'));
