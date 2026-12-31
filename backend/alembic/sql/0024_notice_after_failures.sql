-- ASVS 6.3.5: a notice to the owner when a sign-in succeeds after a run of failed attempts on their account
-- (services/user_notices.after_failures). Only the allowed kinds change; no data is touched.
ALTER TABLE user_notices DROP CONSTRAINT user_notices_kind_check;
ALTER TABLE user_notices ADD CONSTRAINT user_notices_kind_check
  CHECK (kind IN ('password_change', 'password_reset', 'password_reset_code_issued',
                  'mfa_enrolled', 'mfa_backup_codes_replaced', 'mfa_reset',
                  'passkey_registered', 'passkey_removed', 'passkey_blocked_for_review',
                  'failed_sign_ins', 'failed_second_step', 'signed_in_after_failures'));
