# MediBytes – OWASP ASVS 5.0 Authentication and Authorization Assessment

| | |
|---|---|
| Project | MediBytes clinical application (repository `medibytesinternational-netizen/simple-demo`) |
| Standard | OWASP Application Security Verification Standard (ASVS) 5.0.0, May 2025 – chapters V6 Authentication and V8 Authorization |
| Assessment date | 30 December 2026 |
| Code inspected | Branch `feat/audit-improvements`, commit `37aa2c71dece255957e4dd4c06c662ba4a4404d2` (PR #17 into `database`) |
| Prepared for | MediBytes technical lead, security reviewer and management |
| Nature | Assessment only. No application code, configuration or migration was changed. |

**Scope.** Every requirement in V6 (47) and V8 (13) was assessed against the code: backend routes and services, configuration and start-up checks, database migrations and row-level security, frontend sign-in screens, and the automated tests. Earlier security reports were used only to find code, never as proof.

**Limitations.**

- No production or cloud environment was inspected. Where a control depends on a deployed setting, the code-level status is given and the setting is listed in Section 5.
- Test evidence is from GitHub Actions run 52752411147 on commit `37aa2c7`, which passed every job: SQLite, PostgreSQL 18, clinical schema, restricted login with row-level security, coverage and migration round trip. Some focused tests were also run locally. A passing test is supporting evidence, not proof of compliance.
- Line numbers refer to the commit above.

**Status labels.**

- Implemented: the code does what the requirement asks.
- Partly implemented: part of it is in place, or it depends on a switch that is off by default.
- Missing: no control exists.
- Not applicable: the feature the requirement covers does not exist in MediBytes.
- Can't tell: it could not be verified from the repository.

---

## Section 1 – Executive Summary

**What was assessed.** How MediBytes signs staff in (passwords, MFA, passkeys, recovery and sessions) and how it decides what each signed-in person may see and do (roles, patient access, hospital separation and admin functions).

**Overall.** Authentication is strong in code. Passwords are 15+ characters, hashed with Argon2id and throttled without lockout abuse. TOTP and backup codes work once only. Passkeys are a second factor only. Production refuses to start without MFA for every role. Authorization is enforced on the server for every route, and hospital data is separated by forced row-level security.

The main weaknesses are not code defects. They are:

- policy switches that still sit at their less-strict defaults until a decision is made;
- staff are not limited to their own patients (AZ-01, care-team enforcement, is deliberately not built);
- missing authorization documentation for field-level and contextual rules.

| Status | V6 | V8 | Total |
|---|---|---|---|
| Implemented | 24 | 4 | **28** |
| Partly implemented | 13 | 7 | **20** |
| Missing | 0 | 2 | **2** |
| Not applicable | 10 | 0 | **10** |
| Can't tell | 0 | 0 | **0** |
| **Total** | **47** | **13** | **60** |

**Most important gaps (assessment recommendation).**

1. **Any signed-in staff member can open any patient's record (V8.2.2).** Care-team enforcement (AZ-01) is not built, and log mode is off by default.
2. **The common-password and breached-password checks do nothing by default (V6.2.4, V6.2.12).** No password list is deployed and the mode is "log".
3. **Four recovery and MFA switches stay at their less-strict defaults until the lead decides:** operator-chosen passwords (V6.4.1, V6.4.6), legacy 80-bit backup codes (V6.5.2), a 60-second TOTP window (V6.5.5) and an optional identity check on MFA reset (V6.4.4).
4. **Demo starter accounts, one of them an Admin, are seeded as active rows in every PostgreSQL database, production included (V6.3.2).** They cannot sign in without a password.
5. **There is no authorization document for field-level and contextual rules (V8.1.2–V8.1.4).**

No requirement is fully met at production level without the production checks in Section 5. **MediBytes is not ready for security sign-off.**

---

## Section 2 – Authentication Assessment (V6)

Paths are relative to the repository root. `auth.py` means `backend/app/services/auth.py` unless shown as `routes/auth.py`. `config.py` is `backend/app/config.py`.

### V6.1 Authentication Documentation

| ID | Requirement (simple words) | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.1.1 | Document how rate limiting and anti-automation stop brute force and credential stuffing, and how lockout abuse is prevented | Implemented | `README.md:194` (sign-in throttling: 5 failures in 15 min, doubling cooldown up to 15 min, no per-IP lock); `backend/app/services/login_limits.py:1-36` (trusted-device counter kept separate, so an attacker cannot lock staff out); settings `config.py:135-140` | Limit values are marked "pending the lead's approval" (`config.py:135`). Edge/WAF rules are not in the repository. |
| V6.1.2 | Document a list of context-specific words banned in passwords | Partly implemented | `auth.py:74` `_PRODUCT_WORDS` ("medibytes"); person's own id and name `auth.py:103-111`; hospital words `config.py:199-200` `PASSWORD_CONTEXT_WORDS` (empty by default); `README.md:147,196` give categories only | Obtain the hospital's word list (hospital name, wards, departments, system names), record it in the README settings section and set `PASSWORD_CONTEXT_WORDS` in production. |
| V6.1.3 | Document every authentication pathway with its controls and strength | Implemented | `README.md:118-131` "Sign-in pathways (all of them)": password, password plus second factor, Admin reset code, Admin MFA reset, `set_password` and `issue_reset_code` commands, local demo, `X-User-Id` (tests), `X-System-Secret` (system link) | Matches the code in `routes/auth.py` and `backend/app/main.py:100-111`. |

### V6.2 Password Security

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.2.1 | Passwords at least 8 characters (15 recommended) | Implemented | `auth.py:57` `MIN_PASSWORD_LENGTH = 15`, enforced in `check_password_policy` `auth.py:79-100` on change, operator set and reset; test `test_phase1_auth_hardening.py::test_a_password_needs_fifteen_characters` | Older shorter passwords keep working until changed. |
| V6.2.2 | Users can change their password | Implemented | `backend/app/routes/auth.py:302-310` `change_password` calling `auth.py:569` `change_own_password`; UI `frontend/src/components/AccountSecurity.tsx:114-120` | — |
| V6.2.3 | Change needs current and new password | Implemented | `routes/auth.py:267-268` `PasswordChange` (`current_password`, `new_password`); `_check_own_password` `routes/auth.py:271-285`, throttled; test `test_phase2_mfa_and_accounts.py::test_guessing_the_current_password_from_an_open_session_is_throttled` | — |
| V6.2.4 | New passwords checked against at least the top 3,000 common passwords | Partly implemented | `backend/app/services/breached_passwords.py:56` `is_breached`, called from `auth.py:94-99`; `config.py:194-195` `BREACHED_PASSWORDS_MODE` default "log", `BREACHED_PASSWORDS_FILE` default empty; builder `backend/app/build_password_list.py`; production only warns (`config.py:472`) | No list ships, so no check happens by default. Build an approved list, set `BREACHED_PASSWORDS_FILE` and `BREACHED_PASSWORDS_MODE=enforce`, and make production start-up refuse when either is missing. |
| V6.2.5 | No composition rules | Implemented | `check_password_policy` `auth.py:79-100` checks only length, context words and the list; no upper/lower/digit/symbol rules | — |
| V6.2.6 | Password fields are masked | Implemented | `type="password"` at `frontend/src/components/SignIn.tsx:172,196` and `AccountSecurity.tsx:53,116,118`; command line uses `getpass` (`backend/app/set_password.py:46`) | — |
| V6.2.7 | Paste and password managers allowed | Implemented | No `onPaste` blocking or `autoComplete="off"` in `frontend/src`; fields use `current-password`/`new-password` (`SignIn.tsx:173,197`; `AccountSecurity.tsx:54,117,119`) | — |
| V6.2.8 | Password checked exactly as typed (no truncation or case change) | Partly implemented | No truncation: Argon2id (`auth.py:35`), max 1,024 characters (`auth.py:59`). But passwords are Unicode NFKC-normalised: `normalise_password` `auth.py:67-69`, used when checking and setting | NFKC is a modification under a strict reading. The lead must either record it as an accepted deviation (decision D1) or remove the normalisation. |
| V6.2.9 | Passwords of 64+ characters allowed | Implemented | `auth.py:59` `MAX_PASSWORD_LENGTH = 1024`; no `maxLength` on frontend fields; test `test_phase2_auth.py::test_a_password_at_the_length_limit_still_signs_in` | — |
| V6.2.10 | No forced periodic password change | Implemented | No password age or expiry field or logic in `backend/app` or migrations | — |
| V6.2.11 | The context-word list is used | Partly implemented | `auth.py:114` `relies_on_context_words`, applied in `check_password_policy`; tests `test_asvs_v6_remediation.py::test_passwords_made_of_context_words_are_refused`, `::test_the_hospitals_configured_words_are_refused` | Works for the product name and the person's own name; the hospital list is empty (same fix as V6.1.2). |
| V6.2.12 | Passwords checked against breached passwords | Partly implemented | Same mechanism as V6.2.4 (offline list, `breached_passwords.py`); default "log" mode accepts a match with only a security event | Deploy an approved breached-password list with `BREACHED_PASSWORDS_MODE=enforce`. |

### V6.3 General Authentication Security

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.3.1 | Brute-force and credential-stuffing controls implemented as documented | Implemented | `login_limits.py` (atomic counting, progressive cooldown, cap on password checks running at once), used at sign-in, MFA, passkey and reset in `routes/auth.py`; tests `test_phase2_auth.py::test_an_account_cools_down_after_repeated_failures_even_for_the_right_password`, `::test_trusted_browsers_keep_their_own_check_slots_when_unknown_browsers_flood` | Edge/WAF rules unverifiable (Section 5). |
| V6.3.2 | No default accounts (root, admin, sa), or disabled | Partly implemented | No default passwords; an account without a password cannot sign in (`auth.py:165-170`; test `test_phase2_auth.py::test_staff_with_no_password_set_cannot_sign_in`). But `seed_database_users` `backend/app/services/identity.py:68` inserts the demo starter staff, including Admin `u_meera`, as active rows on every PostgreSQL start, production included | Skip starter staff when `MEDIBYTES_ENV=production` (keep only system actors) or seed them inactive, and provision real staff explicitly. |
| V6.3.3 | MFA required to access the application | Partly implemented | `config.py:164-165` `MFA_MODE` default "off". Production refuses to start unless MFA is log or enforce for every role, with log lasting at most 14 days (`production_security_problems` `config.py:315`). Log turns to enforce after the deadline (`effective_mfa_mode` `config.py:301`); tests `test_p4s5_mfa_notices_rollout.py::test_production_refuses_each_unsafe_setting` | Password-only access is possible outside production and during the log window. Confirm production runs `MFA_MODE=enforce` for all four roles. |
| V6.3.4 | No undocumented pathways; same strength everywhere | Implemented | All pathways in `README.md:118-131`. The demo sign-in is confined to development, local database and loopback (`backend/app/local_demo.py:37-62`; default off `config.py:88`). `X-User-Id` only in test mode (`main.py:101-102`), which is refused outside tests. System secret checked in constant time, fails closed (`identity.py:322-327`). Passkey is second factor only | Confirm `LOCAL_DEMO_LOGIN` is unset on the deployed host. |
| V6.3.5 | Users told about suspicious sign-in attempts | Partly implemented | In-app notices for failed attempts on a real account and for a right password with a wrong second step (`backend/app/services/user_notices.py:68` `add_suspicious`, via `security_alerts.py`); `USER_NOTICES` required on in production (`config.py:348-349`) | No notice for "success after several failures" or long inactivity. Unusual location or client is not detectable because no IP or browser data is stored (an approved decision). Wording is provisional. Add a success-after-failures notice and get wording approved. |
| V6.3.6 | E-mail not used as an authentication factor | Implemented | No e-mail reset or code. Reset is an in-person code (`routes/auth.py:319-336`); e-mail is only an optional username | — |
| V6.3.7 | Users told after their credentials change | Implemented | `CREDENTIAL_CHANGES` `user_notices.py:27-37` (password change and reset, reset code issued, MFA enrol and reset, backup codes, passkey changes), written with the audit entry, so command-line changes are covered too; production requires `USER_NOTICES=on`; test `test_asvs_v6_remediation.py::test_every_credential_change_tells_its_owner_and_who_did_it` | Notices are in-app only. Wording is provisional (hospital approval). |
| V6.3.8 | Valid usernames cannot be guessed from messages, codes or timing | Implemented | One message for unknown name, wrong password or no password (`routes/auth.py:34-36,73-76`); a dummy hash runs for unknown names (`auth.py:168-170`); reset gives one answer for every reason (`password_reset.py:118-130`); tests `test_phase2_auth.py::test_a_wrong_password_or_unknown_name_is_refused_with_one_message`, `test_phase1_auth_hardening.py::test_an_unknown_name_costs_as_many_checks_as_a_known_one` | Timing not measured on a production-like host. The tool `backend/tools/measure_auth_timing.py` exists. |

### V6.4 Authentication Factor Lifecycle and Recovery

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.4.1 | System-issued initial passwords or codes are random, expire, and never become the long-term password | Partly implemented | Reset codes: 256-bit random (`backend/app/services/password_reset.py:29`), 15 min (`:30`), single use, only the hash stored (`issue` `:75`, `use` `:118`); the person chooses the password. But `python -m app.set_password` lets an operator type a permanent password (`backend/app/set_password.py:52`); limited only when `SET_PASSWORD_BOOTSTRAP_ONLY` is on, which is off by default (`config.py:181`) | Default `SET_PASSWORD_BOOTSTRAP_ONLY=1`, or require it in production; onboard all staff with reset codes. |
| V6.4.2 | No password hints or secret questions | Implemented | `users` table has no such field (`backend/app/models.py:23` `StaffUser`); none in code or migrations | — |
| V6.4.3 | Forgotten-password reset does not bypass MFA | Implemented | Reset only sets the password and starts no session (`routes/auth.py:319-336`); the next sign-in still asks for the second factor (`backend/app/services/mfa.py` `sign_in_step`); a reset needs an enrolled second factor (`config.py:187`, default on); one Admin cannot do both the MFA reset and the reset code within 24 h; test `test_reset_code_takeover.py::test_an_enrolled_person_gets_a_code_and_is_still_asked_for_the_second_factor` | Depends on MFA being on in production. |
| V6.4.4 | Lost MFA factor: identity proofing as strong as at enrolment | Partly implemented | Admin and operator MFA reset (`routes/accounts.py:125-135`; `backend/app/reset_mfa.py`); identity-check note required only when `MFA_RESET_REQUIRES_IDENTITY_CHECK=1`, off by default (`config.py:184`); note is free text, audited | Turn the switch on (or require it in production) and define an approved identity-proofing procedure, for example badge seen in person, as a structured choice. |
| V6.4.5 | Reminders before expiring credentials expire | Not applicable | No long-lived credential expires: no password expiry, and TOTP seeds, backup codes and passkeys do not expire. Only one-time reset codes and sessions expire. | Revisit if expiring credentials (for example certificates) are added. |
| V6.4.6 | Admins can start a reset but cannot choose or know the password | Partly implemented | In-app Admin only issues a code; the person sets the password (`routes/accounts.py:105-118`). The operator command `set_password` can choose any user's password while `SET_PASSWORD_BOOTSTRAP_ONLY=0` (default) | Same fix as V6.4.1. |

### V6.5 General Multi-factor Authentication Requirements

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.5.1 | Backup codes and TOTP codes work only once | Implemented | `mfa.py:235` `verify`: TOTP accepted only for a step after the last one used (one conditional update); backup codes marked used atomically; tests `test_phase2_mfa_and_accounts.py::test_a_code_is_never_accepted_twice`, `::test_a_backup_code_works_once` | — |
| V6.5.2 | Backup codes under 112 bits stored with a salted password hash | Partly implemented | New codes are 120 bits (`mfa.py:49`) with SHA-256 (`mfa.py:214`), which is allowed. Legacy 80-bit codes (`mfa.py:52`) are still accepted with unsalted SHA-256 while `LEGACY_BACKUP_CODES_ACCEPTED=1`, the default (`config.py:177`) | Set `LEGACY_BACKUP_CODES_ACCEPTED=0` (or require it in production) after staff regenerate codes. |
| V6.5.3 | Codes and TOTP seeds come from a secure random generator | Implemented | Python `secrets` throughout: TOTP seed and backup codes (`mfa.py`), reset codes (`password_reset.py`), passkey challenges (`passkeys.py`) | — |
| V6.5.4 | Codes have at least 20 bits of entropy | Implemented | Backup codes 120 bits (legacy 80), reset codes 256 bits | — |
| V6.5.5 | TOTP valid for at most 30 seconds | Partly implemented | `mfa.py:43` 30-second step, but `ACCEPTED_STEPS = (0, -1)` (`mfa.py:45`) while `TOTP_ACCEPT_PREVIOUS_STEP=1`, the default (`config.py:176`), so a code is valid for up to about 60 s; test `test_asvs_v6_remediation.py::test_the_previous_step_can_be_switched_off` | Set `TOTP_ACCEPT_PREVIOUS_STEP=0` (or require it in production). |
| V6.5.6 | Any factor can be revoked if lost | Implemented | Own passkey removal (`routes/auth.py:514-532`); new backup codes retire old ones; Admin or operator reset removes the TOTP seed, backup codes and passkeys and ends all sessions (`mfa.py:319` `reset`); tests `test_phase3_passkeys.py::test_removing_ones_own_passkey`, `test_phase2_mfa_and_accounts.py::test_an_admin_reset_clears_the_authenticator_and_ends_every_session` | — |
| V6.5.7 | Biometrics only as a second factor | Implemented | The only biometric is passkey user verification, and a passkey only completes a pending password step (`routes/auth.py:171-213`) | Passkeys off by default (`config.py:205`). |
| V6.5.8 | TOTP uses server time, not client time | Implemented | `mfa.py:55` `_epoch = time.time`; the client sends only the code | Production server clock sync is operational (Section 5). |

### V6.6 Out-of-Band Authentication

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.6.1 | SMS or phone codes only with safeguards | Not applicable | No SMS or phone codes (`mfa.py` docstring; no SMS library in `backend/requirements.txt`) | — |
| V6.6.2 | Out-of-band requests bound to the original request | Not applicable | No out-of-band authenticator (no SMS, e-mail or push). Reset codes are in-person recovery codes, assessed under V6.4. | — |
| V6.6.3 | Code-based out-of-band protected by rate limiting | Not applicable | No such mechanism. Reset-code guesses are still throttled separately (`login_limits.py:154-156`). | — |
| V6.6.4 | Push notifications rate-limited | Not applicable | No push notifications in code or dependencies | — |

### V6.7 Cryptographic Authentication

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.7.1 | Certificates used to verify assertions are protected from change | Not applicable | Passkey attestation is "none", so no certificates are used (`backend/app/services/passkeys.py:15-19`). Trust settings come only from configuration (`WEBAUTHN_RP_ID`, `WEBAUTHN_ORIGINS`) and are checked at start-up; test `test_phase3_passkeys.py::test_the_rp_id_and_origin_never_come_from_the_request` | If stored passkey public keys are treated as in scope, consider revoking the app login's UPDATE on those columns. |
| V6.7.2 | Challenge at least 64 bits and unique | Implemented | `passkeys.py:62` `CHALLENGE_BYTES = 32` (256 bits), random, 5 min (`:61`), single use, bound to person and purpose; database check on length (`backend/alembic/sql/0016_passkeys.sql:39`); test `test_phase3_passkeys.py::test_a_sign_in_challenge_cannot_be_replayed` | — |

### V6.8 Authentication with an Identity Provider

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V6.8.1 | Identity cannot be spoofed across identity providers | Not applicable | Sign-in is local only (`auth.py` docstring). No SAML, OIDC, OAuth or JWT code or library in backend, frontend or dependencies. | Re-assess if hospital single sign-on is added. |
| V6.8.2 | Signatures on assertions always checked | Not applicable | As above. Sessions are signed server cookies, not identity-provider tokens. | — |
| V6.8.3 | SAML assertions used once | Not applicable | No SAML | — |
| V6.8.4 | Identity-provider authentication strength checked | Not applicable | No identity provider | — |

---

## Section 3 – Authorization Assessment (V8)

`identity.py` is `backend/app/services/identity.py`. `policy.py` is `backend/app/services/policy.py`.

### V8.1 Authorization Documentation

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V8.1.1 | Documented rules for function-level and data-level access | Partly implemented | Code table `PERMISSIONS` `identity.py:154-194`, kept in step by tests (`test_phase6_role_route_matrix.py::test_the_matrix_covers_every_role_and_guarded_route`, `test_authz_policy.py::test_decide_answers_exactly_as_the_permission_table`); prose in `README.md:220-224`. The only full role × action matrix is in an older untracked assessment and is out of date. No written rule for which patients each role may open. | Add a tracked, versioned role × action matrix tested against `PERMISSIONS`, plus the patient-access rule, stating that AZ-01 is open. |
| V8.1.2 | Documented field-level read and write rules | Partly implemented | Billing field rules in `README.md:224`; no field-level rules for clinical data per role; Admin clinical read access undecided (D-AZ-04) | Write a field matrix per resource (demographics, drafts, billing, audit, accounts) × role × read/write. |
| V8.1.3 | Documented contextual attributes (time, location, IP, device) used in decisions | Missing | No such document. The code deliberately uses no IP or device (no IP stored: `backend/app/main.py:181-196` `AccessLogPrivacy`). Only time-based items exist: idle timeout `config.py:134`, password re-entry window `auth.py:502` `REAUTH_SECONDS`, break-glass expiry `config.py:214`. | Document which attributes are used (session age, idle time, re-auth recency, break-glass window) and which are excluded on purpose, and why. |
| V8.1.4 | Documented thresholds and actions for contextual factors | Missing | Thresholds exist only as provisional config comments (`config.py:133-134` idle; `config.py:141-152` alerts, log only; `config.py:210-212` clinical-signing re-auth, off) | Add a table of factor, threshold, action (allow, step-up, deny, alert) and owner, with approved values. |

### V8.2 General Authorization Design

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V8.2.1 | Functions restricted to users with explicit permission | Implemented | `require(action)` `identity.py:337-361` fails closed and records refusals (`policy.py`). Guard tests in `backend/tests/test_route_authorization.py`: `test_every_route_has_a_declared_authorization` (every route has `require` or a documented exception), `test_nobody_signed_in_is_refused_on_every_other_route`; `test_phase6_role_route_matrix.py::test_a_role_without_the_action_is_refused_before_the_handler` | Clinical read routes are open to every signed-in role by design. |
| V8.2.2 | Access to specific records restricted (IDOR/BOLA) | Partly implemented | Records are bound to the open patient: `owned_record` `backend/app/routes/common.py:134` (404 for another patient's record), patient gate `identity.py:303` on every clinical module, own-event check (AZ-18), tenant key on lookups; tests `test_phase3_patient_access.py::test_another_patients_record_is_not_found_and_nothing_changes`. **But** `decide_patient` (`policy.py:61`) checks only that the patient exists, so any signed-in staff member can open any patient. Care-team check is log-only (`backend/app/services/care_team.py` `observe`), `CARE_TEAM_MODE` defaults to off (`config.py:209`) and cannot enforce. `GET /api/patients` (`backend/app/routes/platform.py:79`) lists all patients. | AZ-01: build care-team enforcement in `decide_patient` with break-glass, filter patient lists, and add role × relationship tests (design: `docs/reports/security/MediBytes_AZ-01_Care_Team_Enforcement_Design.md`). Needs D-AZ-01..04 and assignment data. |
| V8.2.3 | Field-level access restricted (BOPLA) | Partly implemented | Billing figures removed server-side for roles without `revenue_work` (`backend/app/routes/hospital.py:61` `_without_billing`, used at `:76,:289`); actor fields always from the session, never the request body (tests `test_foundation.py::test_acting_user_is_recorded_not_taken_from_the_request_body`, `test_role_access_security.py::test_names_sent_in_a_request_body_are_ignored_on_every_draft_and_consent_write`); draft content re-validated by feature schemas | No other per-role field rules for reads or writes. Features without a schema store content as sent. Request models do not reject unknown fields. Add field rules per resource, schemas for all editable features, and `extra="forbid"` on request models. |
| V8.2.4 | Adaptive controls on context at session start and during the session | Partly implemented | Idle timeout 30 min, provisional (`config.py:134`, enforced in `auth.py:343` `session_user_id`); 8 h absolute session limit; password re-entry for high-risk actions (`auth.py:546` `require_recent_password`); clinical-signing re-auth built but off (`auth.py:562`, `config.py:212`); suspicious-sign-in alerts are log only | No device, location or time-of-day controls; no IP stored by hospital decision. Decide and document the adaptive rules, then enforce or formally accept them. |

### V8.3 Operation Level Authorization

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V8.3.1 | Authorization enforced on the server, not in browser code | Implemented | Frontend only mirrors server permissions (`frontend/src/session.ts:7-10` `useCan` reads `allowed_actions` from `/api/meta`, computed from `PERMISSIONS` in `platform.py`); every refusal is on the server (`main.py` auth middleware, `require`, `owned_record`, row-level security); tests call the API directly, bypassing the UI | — |
| V8.3.2 | Changes to authorization take effect immediately | Implemented | `session_user_id` `auth.py:343` runs on every request: a deactivated user's session is revoked, and in clinical mode the role is re-read from the `users` row (`auth.py:310` `_role_in_force`), ending all sessions on a role change; `backend/app/set_role.py` changes the role and ends sessions together; tests `test_phase3_sessions.py::test_a_role_changed_directly_in_sql_still_ends_sessions_at_the_next_request`, `test_phase2_auth.py::test_deactivating_a_user_ends_their_sessions_at_once_and_for_good` | A role change made directly in SQL is enforced but not audited. |
| V8.3.3 | Access uses the original user's permissions, not an intermediary's | Partly implemented | The acting user always comes from the session. The hospital system link is its own limited subject (`identity.py:57-61`, `system_secret_ok` `identity.py:322-327`) and cannot open other routes (`main.py` `_is_system_route`). | The database uses one shared app login, and row-level security separates hospitals only, not users. Background jobs (`backend/app/integrations/outbox.py`, `backend/app/services/tasks.py`) run with no originating user. Document background jobs and outbound calls as fixed-scope system subjects. |

### V8.4 Other Authorization Considerations

| ID | Requirement | Status | Evidence | Fix / note |
|---|---|---|---|---|
| V8.4.1 | Cross-tenant (cross-hospital) controls | Implemented | Forced row-level security on every tenant table (`backend/alembic/sql/0006_rls.sql:4-17`, `0010_tenants_rls.sql:8-9` and later migrations); tenant set per transaction (`backend/app/db.py:140-146`); app filter `backend/app/repositories/base.py` `in_this_hospital`; production refuses a login that could bypass row security; tests `test_phase4_rls.py`, `test_az02_two_hospitals.py` passed in CI run 52752411147 (restricted login job) | Production database login and schema settings unverifiable (Section 5). |
| V8.4.2 | Admin functions protected by several layers | Partly implemented | Admin-only actions through `require`; high-risk Admin actions need a password re-entered within 5 minutes (`backend/app/routes/accounts.py:37-38`, used at `:105,:125`; demo reset; credits); recovery separation rules (24 h); production requires MFA for every role; operator commands run only on the server | No device-posture or contextual-risk checks. Other Admin functions (audit view, revenue work, insights) need only the session. Add step-up on all Admin writes and audit export, or accept and document the risk. |

---

## Section 4 – Missing and Partly Implemented Requirements

Priority is **this assessment's recommendation**. OWASP does not rate severity.

| Priority | Requirement ID | Current gap | Exact fix required |
|---|---|---|---|
| High | V8.2.2 | Any signed-in staff member can open any patient (AZ-01); patient list shows everyone | Build care-team enforcement in `policy.decide_patient` with break-glass, allow `CARE_TEAM_MODE=enforce`, filter `/api/patients`, add tests – after D-AZ-01..04 and real assignment data |
| High | V6.3.3 | MFA off by default; password-only possible during the 14-day log window | Confirm production `MFA_MODE=enforce` with all four roles; optionally shorten or remove the log window |
| High | V6.2.4, V6.2.12 | No common or breached password list deployed; mode "log" | Build an approved list, set `BREACHED_PASSWORDS_FILE` and `BREACHED_PASSWORDS_MODE=enforce`; make production start-up refuse otherwise |
| Medium | V6.4.1, V6.4.6 | Operator can choose a user's permanent password | Default `SET_PASSWORD_BOOTSTRAP_ONLY=1` or require it in production; onboard with reset codes |
| Medium | V6.4.4 | Identity check on MFA reset optional; free text | Require `MFA_RESET_REQUIRES_IDENTITY_CHECK=1`; define an approved proofing procedure as a structured choice |
| Medium | V6.3.2 | Demo starter staff (including an Admin) seeded active in production databases | Skip or deactivate starter staff when `MEDIBYTES_ENV=production` |
| Medium | V8.2.3 | No per-role field rules beyond billing; unknown request fields not rejected | Field rules per resource; schemas for all editable features; `extra="forbid"` on request models |
| Medium | V8.4.2 | Admin reads and lower-risk writes need only the session | Step-up on all Admin writes and audit export, or document risk acceptance |
| Medium | V8.1.1, V8.1.2 | No tracked, current authorization matrix or field rules | Add versioned role × action and field matrices tested against `PERMISSIONS` |
| Low | V6.5.2 | Legacy 80-bit backup codes accepted with unsalted hash | Set `LEGACY_BACKUP_CODES_ACCEPTED=0` after regeneration |
| Low | V6.5.5 | TOTP window about 60 s | Set `TOTP_ACCEPT_PREVIOUS_STEP=0` |
| Low | V6.2.8 | Passwords NFKC-normalised | Record an accepted deviation (D1) or remove normalisation |
| Low | V6.1.2, V6.2.11 | Hospital context-word list not set | Obtain the list, document it, set `PASSWORD_CONTEXT_WORDS` |
| Low | V6.3.5 | No success-after-failures notice; wording provisional | Add the notice; approve wording |
| Low | V8.2.4, V8.1.3, V8.1.4 | Contextual rules undocumented; clinical-signing re-auth off; alerts log only | Document attributes, thresholds and actions; switch on approved controls |
| Low | V8.3.3 | Background jobs have no originating user; database cannot tell users apart | Document system subjects and their scopes |

---

## Section 5 – External Decisions and Configuration

| Needed from | Requirement IDs | What is needed |
|---|---|---|
| Clinical lead | V8.2.2, V8.1.1, V8.1.2, V8.2.3, V8.2.4 | AZ-01 decisions D-AZ-01..04 (enforce care team or sign risk acceptance; outside-team behaviour; Admin clinical access); approval of idle timeout and clinical-signing re-auth (D-AZ-14) |
| Hospital | V6.1.2, V6.2.11, V6.3.5, V6.3.7, V6.4.4, V8.2.2 | Context-word list; approval of notice wording; identity-proofing procedure for MFA reset; authoritative care-team assignment source; policy on IP and device data (currently not stored) |
| Technical lead / security policy | V6.2.8, V6.4.1, V6.4.6, V6.5.2, V6.5.5, V6.3.2, V8.1.3, V8.1.4, V8.4.2 | Decisions D1–D9 (unsigned): NFKC, set-password bootstrap, legacy backup codes, TOTP previous step, identity check; production onboarding; contextual-rule thresholds; Admin step-up scope |
| Licensing / approval | V6.2.4, V6.2.12 | An approved, licensed common and breached password list |
| Production or cloud access | V6.3.3, V6.3.4, V6.3.1, V6.3.8, V6.5.8, V8.4.1, V6.7.1 | Confirm `MFA_MODE`, `MFA_REQUIRED_ROLES`, `USER_NOTICES`, `LOCAL_DEMO_LOGIN` unset, `CLINICAL_PG_SCHEMA` and restricted database login, `WEBAUTHN_RP_ID` and origins (hostname still unconfirmed); edge/WAF rate limits; timing measurement on staging; server clock sync |

---

## Section 6 – Final Conclusion

- **Implemented (28):** strong password rules and storage, throttling that cannot be used to lock staff out, single-use MFA codes, secure random generation, passkey challenges, factor revocation, no user enumeration, server-side function authorization on every route, immediate effect of role changes, and forced row-level separation between hospitals.
- **Partly implemented (20):** mostly controls that are built but wait on a switch, a list or a decision: password lists, MFA in production, recovery hardening switches, the demo-account seed, the hospital word list, field-level and contextual authorization, Admin step-up, and above all patient-level access (AZ-01).
- **Missing (2):** documentation of contextual attributes and of their thresholds and actions (V8.1.3, V8.1.4).
- **Not applicable (10):** SMS, push, out-of-band, identity-provider and certificate requirements, and credential-renewal reminders, because MediBytes has none of these mechanisms.
- **Cannot currently be verified:** every production setting in Section 5. No requirement was marked "Can't tell" because each was assessed at code level, but production compliance is unproven.

**Sign-off.** The implementation is **not ready for security sign-off**. Before sign-off:

- AZ-01 needs either enforcement or a signed risk acceptance;
- the policy switches in Section 4 must be decided and set;
- an approved password list must be deployed;
- production configuration must be verified by someone with authorized access.

This report does not claim ASVS compliance at any level.
