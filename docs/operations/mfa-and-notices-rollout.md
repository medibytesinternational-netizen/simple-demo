# MFA and sign-in notices in production (D-AZ-05, D-AZ-07)

For the technical lead and the server operator. Decisions approved 2026-12-29; this document records how the code
enforces them. It does not record any hospital approval or deployment date.

## 1. Before the first production deployment

| Prerequisite | Status to confirm |
|---|---|
| Hospital approval of the notice wording (`backend/app/services/user_notices.py`) is documented | **Not yet given. Production must not be deployed until it is documented.** The wording stays provisional in the code. |
| `MFA_ENCRYPTION_KEY` (base64 of 32 random bytes) and `MFA_ENCRYPTION_KEY_ID` are held in the deployment's secret store, the same for every worker, kept as long as the seeds | The secret store is the deployment's existing one; no key-management provider is chosen here. Losing the key means everyone sets up their authenticator again. |
| Migration `0020_security_rollout` is applied (the app migrates at start-up with `MIGRATION_DATABASE_URL`) | `SELECT version_num FROM alembic_version` = `0020_security_rollout` |
| The application login is provisioned again after the migration: `python -m app.provision_db_role medibytes_app` | It gets SELECT and INSERT only on `security_rollout`; production refuses to start if it can UPDATE, DELETE or TRUNCATE it, or if the table's triggers are missing |
| Staff who will be off-site or on nights know they need an authenticator app on a phone, or a security key | Clinical lead |

## 2. Required production configuration

Production (`MEDIBYTES_ENV=production`) refuses to start, and the operator commands `set_password`,
`issue_reset_code` and `reset_mfa` refuse to run, unless all of these hold:

| Setting | Required value |
|---|---|
| `MFA_MODE` | `log` (only during the enrolment period, with `MFA_LOG_UNTIL`) or `enforce`. `off` is refused. |
| `MFA_REQUIRED_ROLES` | all four roles: `doctor,senior_doctor,junior_doctor,nurse` |
| `MFA_ENCRYPTION_KEY`, `MFA_ENCRYPTION_KEY_ID` | set and valid |
| `MFA_LOG_UNTIL` (with `MFA_MODE=log`) | a date `YYYY-MM-DD` (hospital time), not past, at most 14 days ahead |
| `USER_NOTICES` | `on` |

The operator commands read their own shell's environment: run them with the same settings as the server, or they
refuse. Development and test are unchanged.

## 3. The 14-day enrolment period

1. Set `MFA_MODE=log`, all four roles, and `MFA_LOG_UNTIL` to the last day of the period (at most 14 days ahead).
2. **The first production start fixes that date for the hospital** in `security_rollout`. Concurrent starts cannot
   fix different dates: the first write wins, and every process reads it back.
3. During the period, staff who have set up a second step are asked for it; those who have not can still sign in with
   their password, and a `mfa_not_enrolled` security event is written. The Admin's Sign-in help list shows who is
   "Required, not set up". The start-up log warns with the deadline.
4. **From the day after the deadline MFA is enforced**, in running processes too (no restart needed): everyone
   without a second step is taken through set-up at their next sign-in before any session starts.
5. Before the deadline, change the configuration to `MFA_MODE=enforce`. After the deadline, a process configured
   with `log` refuses to start, so a restart with `log` left in place is an outage.

`MFA_LOG_UNTIL` can shorten the period for the running processes, never extend it: a later date than the fixed one
refuses the start. A first production start in `enforce` fixes a deadline already past, so a later switch to `log`
is refused too.

## 4. Changing an established deadline (authorised migration only)

There is no setting, command or screen that changes it. The application login cannot UPDATE or DELETE the row, and a
trigger refuses UPDATE, DELETE and TRUNCATE for every login, the owner included.

A change needs, in order:

1. A written approval by the technical lead, with the reason and the new date.
2. A new Alembic migration, reviewed like any code change, that in one transaction:
   ```sql
   SELECT set_config('app.tenant_id', '<hospital id>', true);   -- row-level security applies to the owner too
   ALTER TABLE security_rollout DISABLE TRIGGER trg_security_rollout_fixed;
   UPDATE security_rollout SET mfa_log_until = DATE '<YYYY-MM-DD>' WHERE tenant_id = '<hospital id>';
   ALTER TABLE security_rollout ENABLE TRIGGER trg_security_rollout_fixed;
   ```
3. Running it with the owner login (`MIGRATION_DATABASE_URL`) and recording the run with the approval.

Production refuses to start if the trigger is left disabled.

## 5. Recovery when someone loses their second step

| Account | Who recovers it |
|---|---|
| Junior Doctor, Nurse | An Admin in the app (Sign-in help: reset code, or reset authenticator and passkeys). One Admin cannot do both steps for one person within 24 hours. |
| Senior Doctor, Admin | The server operator only (D-AZ-06): `python -m app.issue_reset_code <user_id> --reason "..." --operator "..."` and `python -m app.reset_mfa <user_id> --reason "..." --operator "..." [--identity-check "..."]`. The reason, the stated operator name and the server account are audited; both steps by one server account within 24 hours write an `operator_both_steps` security event. |

Anyone can first try one of their backup codes. Out-of-hours recovery of Senior Doctor and Admin accounts needs an
operator on call.

## 6. Sign-in notices

With `USER_NOTICES=on`, each person is told on their own pages about changes to their password, authenticator,
backup codes or passkeys (saying whether they, an Admin, the server operator or an automatic check did it) and about
failed sign-in attempts on their account. Only that person can see or dismiss a notice, within their hospital.
A notice about a credential change is written in the same transaction as the change: if it cannot be written, the
change does not happen. Notices about failed attempts are written in the background and dropped, with a warning in
the log, if they cannot be. There is no email or SMS. Expect one "authenticator set up" notice per person during
the enrolment period.

## 7. Rollback

The settings and migration 0020 are additive; an earlier release ignores the table. Rolling back the release does not
re-open the log stage for a release that has these checks: the fixed deadline stays in the database.
