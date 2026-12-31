# MediBytes – Phase 2 Authentication Hardening: Implementation Report

| | |
|---|---|
| Date | 23 December 2026 |
| Branch | `feat/audit-improvements` (PR #17 into `database`), on top of Phase 1 commit `a7d7849` |
| State | Committed and pushed as `f81b478` (with Phase 3 A and B), including the fixes for review findings H1, H2 and M1 (section 2.8). Not deployed. |
| Scope | Phase 2 ("high priority") of *MediBytes_Authentication_Security_Assessment_and_Implementation_Plan.md* only. No Phase 3 or Phase 4 work. |

## 1. Summary

All six Phase 2 areas are implemented behind safe defaults. Nothing changes for staff until an operator switches it on:
- `MFA_MODE=off`.
- `BREACHED_PASSWORDS_MODE=log`, with no list file.

Things that apply straight away:
- Password change and reset codes are available.
- High-risk Admin actions ask for the password again.
- Sign-in throttling is shared through the database.

The final independent security review found two High findings and one Medium finding that were then fixed (section 2.8):
- **H1:** replacing an authenticator now needs a current code from it.
- **H2:** one Admin can no longer do both recovery steps for the same person within 24 hours.
- **M1:** start-up refuses unknown role ids in `MFA_REQUIRED_ROLES`.

One known gap remains for a lead decision (**M-A**, section 2.3): for a staff member with no authenticator, which is everyone while `MFA_MODE=off`, one Admin can issue a reset code, use it, and sign in as that person, including a Senior Doctor. **Closed on 29 December 2026; see section 2.3.**

Test results are in section 7.

The rollout still depends on these decisions:
- Approving the MFA rollout itself.
- Choosing a breached-password list.
- Reviewing the design choices in section 4.

Production checks are listed in section 9.

## 2. What was implemented

### 2.1 TOTP two-step sign-in (`backend/app/services/mfa.py`)

**Codes**
- RFC 6238 time-based codes: HMAC-SHA1, 6 digits, 30-second steps.
- Checked against the RFC test vectors.
- Accepted steps: the current step and the one before it. Future steps are never accepted.

**Replay protection**
- The last accepted step is stored in `mfa_factors.last_step`.
- One conditional UPDATE accepts a code only for a later step. A replayed code, or the same code sent twice at once, is refused (tested).

**Seed storage**
- The seed (20 random bytes) is stored as AES-256-GCM ciphertext.
- The key comes from `MFA_ENCRYPTION_KEY`, using the same key format and rotation list as `FILE_ENCRYPTION_KEY`. The loader in `file_crypto.py` was generalised; file encryption behaves exactly as before.
- The associated data names the hospital and the person, so a seed copied onto another account fails to decrypt (tested).

**Backup codes**
- 10 codes of 80 bits each, shown once and stored as SHA-256.
- Each works once (a conditional UPDATE).
- A new set retires the old set.

**Rollout**
- `MFA_MODE` is `off`, `log` or `enforce`, combined with `MFA_REQUIRED_ROLES`.
- `off`: nobody is asked.
- `log`: anyone who has set it up is asked. Staff in a required role without it still sign in, and a `mfa_not_enrolled` security event is written.
- `enforce`: required roles must set it up at their next sign-in before a session starts.
- Rollout order: `doctor` (Admin), then `senior_doctor`, then the rest.
- Start-up refuses an unknown mode, refuses `MFA_MODE` other than `off` without a valid key, and refuses an unknown role id in `MFA_REQUIRED_ROLES` (section 2.8, M1).

**Sign-in flow**
- The right password alone starts no session.
- A pending step is kept in the signed session cookie for 5 minutes: who signed in, the name typed, and the time. During setup it also holds the new seed, which the person is being shown anyway.
- `POST /api/auth/login/mfa` finishes the sign-in. The path sits under `/api/auth/login`, so the browser sends its device cookie.
- The sign-in attempt stays counted in the throttle until a code is right, and every code tried is counted. The right password therefore cannot be reused for unlimited code guesses (tested: limit − 1 wrong codes, then 429).

**Enrolment and recovery**
- Enrolment while signed in needs the password re-entered in the last 5 minutes. It is confirmed by the first right code.
- Replacing an authenticator that is already set up, or making new backup codes, also needs a current code from it or a backup code (section 2.8, H1). First-time enrolment is unchanged.
- Recovery by backup code at sign-in.
- Recovery by an Admin through `POST /api/accounts/{id}/mfa-reset`, which clears the seed and backup codes, ends every session (new session-end reason `mfa_reset`) and is audited.
- Recovery by the operator command line, `python -m app.reset_mfa <user_id>`, for an Admin with no other Admin available. This resets the authenticator only and never changes a password; the operator sets a password with the existing `python -m app.set_password <user_id>`.
- No SMS or e-mail codes.

**Audit entries:** `mfa_enrolled`, `mfa_backup_code_used`, `mfa_backup_codes_replaced` and `mfa_reset`.

**Security events:** `mfa_failed` and `mfa_not_enrolled`. Neither records the code.

### 2.2 Self-service password change: `POST /api/auth/password`

- The current password is required, checked with the same function and hash upgrade as sign-in.
- Wrong current passwords are throttled like sign-in, so an open session cannot be used to guess the password (tested).
- The new password goes through the Phase 1 policy function, which now includes breached-password screening.
- Hashing uses the central `hash_password`.
- Every other session of the person is revoked; the current session is kept (tested).
- Audited as `password_change`, with the person as actor and no password or hash.
- Only available from a real signed-in session. The test harness's header identity is refused.

### 2.3 Admin-assisted password reset (`services/password_reset.py`, `routes/accounts.py`)

**Issuing a code** (`POST /api/accounts/{id}/reset-code`)
- Needs the new `manage_accounts` permission (Admin only) and a password re-entered in the last 5 minutes.
- Refused for one's own account (403) and for an unknown or inactive person (404).
- Refused (403) if the same Admin reset that person's authenticator in the last 24 hours (section 2.8, H2).

**The code**
- 32 random bytes (`secrets`), base32, 52 characters, shown once in groups of four.
- Only SHA-256 is stored (`password_reset_codes`).
- Expires after 15 minutes and works once; a conditional UPDATE means a race has only one winner (tested).
- A new code retires earlier unused ones.

**Using a code** (`POST /api/auth/reset`, on the sign-in page under "Use a reset code")
- Throttled by the name typed.
- Gives one answer for a wrong code, a wrong name or an expired code.
- A refused new password does not spend the code.
- Success ends every session of the person.

**Records**
- Audited as `password_reset_code_issued` and `password_reset`, with expiry time and issuer only.
- A failed use goes to the security log (`reset_code_failed`), not the audit chain, in line with the Phase 5 decision not to audit failed sign-ins.
- No entry anywhere holds a code or a password (tested).
- No e-mail reset flow.

**Known gap, pending lead decision (M-A): one Admin can sign in as a clinical account that has no authenticator**
- **Who is affected:** every account while `MFA_MODE=off` (the default), and, after rollout, anyone who has not yet set up an authenticator (including anyone not in `MFA_REQUIRED_ROLES`).
- **Scenario:** an Admin issues a reset code for, say, a Senior Doctor, types it on the sign-in page with a new password, and signs in as that doctor. The password is then the only factor. The H2 rule (section 2.8) does not apply, because no authenticator reset is needed.
- **Under `enforce`:** if that person is in a required role and not yet enrolled, the Admin is also asked to set up an authenticator at that sign-in, and can enrol their own phone. Recovery is then an authenticator reset by another Admin.
- **What it allows:** acting as a clinician, for example approving notes or signing discharges in their name. Phase 2 introduced this: before it, only the server operator could set a password.
- **What limits it today:**
  - both steps are audited: `password_reset_code_issued` with the Admin's id, then `password_reset` with `issued_by`;
  - the real person notices, because their password stops working and every session they had open ends;
  - re-authentication is required to issue the code.
- **Options for the lead:**
  1. Require a second Admin to approve a reset code for clinical roles (`senior_doctor`, `junior_doctor`, `nurse`).
  2. Accept it until clinical staff have enrolled in MFA. Once someone has enrolled, taking over the account also needs an authenticator reset, which H2 makes a two-Admin action.
  3. Add a notification to the person when a code is issued (no notification channel exists yet).
- **Status:** **closed in code on 29 December 2026; the lead still has to confirm the choice.** An Admin can no longer issue a reset code for someone whose sign-in would not ask for a second factor they already have (`mfa.sign_in_step` other than `verify`). The server operator issues it with `python -m app.issue_reset_code <user_id>`. `RESET_CODE_REQUIRES_SECOND_FACTOR=0` restores the earlier policy. Still open: one Admin can issue a code, wait 24 hours, and then reset the authenticator (the separation window).

### 2.4 Breached-password screening (`services/breached_passwords.py`)

- **Offline only.** The list is an operator-supplied file (`BREACHED_PASSWORDS_FILE`): sorted, upper-case SHA-1 hashes, optionally followed by `:count`. That is the format of the Have I Been Pwned "Pwned Passwords" download.
- **Lookup:** a binary search on the file, so the list can be any size with no memory use.
- **No outbound call:** the HIBP range API was **not** implemented, because it needs the hospital's approval.
- **Modes:**
  - `off`: no check.
  - `log` (default): a match is accepted and a `breached_password` security event is written.
  - `enforce`: a match is refused.
- **Coverage:** applied inside the single policy function, so the command line, self-service change and reset codes are all screened the same way (tested).
- **Missing list:** a list that can't be read is logged and never blocks setting a password.
- **Blocker:** no list ships with the app. Until the hospital chooses one, screening compares against nothing.

### 2.5 Re-authentication for high-risk Admin actions

- `POST /api/auth/reauth` checks the password (throttled) and sets `user_sessions.reauth_at`, the new column in migration 0014.
- The route dependency `auth.require_recent_password` accepts only a value from the last 5 minutes **on the same server-side session row**. Another session of the same person doesn't count (tested), and no header, role or browser state can stand in for it (tested).
- A refusal is a 403 with `X-MediBytes-Reauth: required`. The app then asks for the password once and retries.
- **Actions covered** (taken from the existing code):
  - `POST /api/demo/reset` (workspace reset);
  - `POST /api/credits/packs` (buying credits);
  - `POST /api/accounts/{id}/reset-code` and `/mfa-reset` (new);
  - `POST /api/auth/mfa/setup` and `/api/auth/mfa/backup-codes` (one's own second factor).
- Clinical sign-offs are **not** covered: the roadmap leaves them to a clinical-lead decision.
- Role permissions are unchanged; re-authentication never widens them (tested).
- The test harness's `X-User-Id` identity exists only under `MEDIBYTES_ENV=test`, which start-up refuses outside pytest. It has no session to bind to and is let through, so the existing tests keep working.

### 2.6 Shared login throttling (`services/login_limits.py`)

- Counters moved from process memory to the PostgreSQL/SQLite table `login_throttle`. They are shared by every worker and survive a restart (tested with separate processes).
- The rules are unchanged:
  - per name for browsers without a device cookie, and per trusted device;
  - limit 5 within 15 minutes;
  - 60-second cooldown doubling up to 15 minutes;
  - a success clears only the counter it used.
- Each failure is **one conditional UPDATE** that counts only while not locked, so racing attempts each get their own count. The lock time is then raised only, never lowered.
- Keys are HMAC-SHA256 hashes keyed with `SESSION_SECRET`, so typed names (which can contain a password typed in the wrong field) are never stored. Every worker must share one `SESSION_SECRET`; production already requires it to be set.
- The table has tenant row-level security.
- The cap on password checks running at once stays per process: it protects that process's CPU.
- The attempt is now counted before waiting for a check slot, so a slot is held only while hashing. An attempt refused as busy (503) now stays counted.
- SQLite development and test support is kept: the same statements run on SQLite.

### 2.7 Frontend

- **Sign-in page:** authenticator step, setup at sign-in (setup key plus `otpauth://` link), backup codes shown once, and "Use a reset code".
- **"Your sign-in" dialog** in the header: change password, set up or replace the authenticator, new backup codes.
- **Password prompt:** a global dialog for re-authentication.
- **Doctors & Staff page:** a "Sign-in help" section for Admins (reset code, reset authenticator).
- **No QR code** is drawn: that needs a new library. Staff type the setup key or open the `otpauth://` link on their phone.

### 2.8 Fixes from the final security review (H1, H2, M1)

**H1. Replacing an authenticator needs a current code from it** (`routes/auth.py`, `services/mfa.py`)
- The problem: with someone's password and their open session, a person could replace that person's authenticator with their own phone, or make new backup codes, without ever holding the real second factor.
- `POST /api/auth/mfa/setup` and `POST /api/auth/mfa/backup-codes` now take `{"code": ...}`. When the person already has an authenticator, the code must be a current authenticator code or an unused backup code, checked by the existing `mfa.verify`:
  - an authenticator code is spent (no replay);
  - a backup code is spent and audited (`mfa_backup_code_used`).
- A missing or wrong code is refused (400). A wrong code writes an `mfa_failed` security event, and guesses are throttled with the person's other password and code checks (5, then 429).
- The password re-entry from the last 5 minutes is still required as well.
- `confirm_setup` will not overwrite an existing authenticator unless the setup began with a proven code (`may_replace`). This closes two narrow paths:
  - a setup started before the person enrolled in another session is refused at confirmation (409);
  - a sign-in setup started before the person enrolled in another session is refused (401, sign in again).
- First-time enrolment is unchanged: no code is asked when there is no authenticator.
- Frontend: "Your sign-in" shows a "Current code or backup code" field when an authenticator is set up. "Move to a new phone" and "New backup codes" stay disabled until it is filled in.

**H2. Separation of duties between the two recovery steps** (`routes/accounts.py`)
- The problem: one Admin could reset a person's authenticator, issue that person a reset code, use it, and then sign in as them. That includes a Senior Doctor, so the Admin could sign clinical records in their name.
- The rule: the same Admin cannot both reset a person's authenticator and issue that person a password reset code within 24 hours, in either order.
  - The refusal is 403: "Another Admin must do this …". It writes an `admin_separation_refused` security event and changes nothing.
  - Repeating the same step (for example, a second reset code) is still allowed.
  - A different Admin, or the server operator, can do the other step. The operator uses two separate commands: `python -m app.reset_mfa <user_id>` resets the authenticator only (it never changes a password), and `python -m app.set_password <user_id>` sets a new password only (it never touches the authenticator).
  - The security event names the person (`account`) and the Admin who tried (`actor`). It never contains a code or password.
  - It does **not** cover someone with no authenticator: there, a reset code alone is enough (M-A, section 2.3).
  - Admin-to-Admin recovery follows the same rule.
- What counts as having done the other step:
  - reset codes: `password_reset_codes.issued_by` and `created_at` (real time);
  - authenticator resets: the acting user recorded on the tamper-evident `mfa_reset` audit entry, compared using the same clock that stamps audit entries.
- No schema change was needed.
- **Concurrency:** before checking, the request makes a no-op update of the target's `users` row. On PostgreSQL this takes the row lock until the action commits; on SQLite it takes the database write lock. The check and the action run in one transaction, so two requests for the same person run one after the other and the second sees the first.
  - Tested by sending both steps three times each at the same moment: only one kind ever succeeds.
  - A mutation check confirms the test is meaningful: with the lock disabled, the same test failed 4 out of 6 times on PostgreSQL. With the lock it passed every run.
  - On SQLite a waiting request may fail with "database is locked" instead of waiting. That still fails closed.

**M1. `MFA_REQUIRED_ROLES` must name real role ids** (`config.py`)
- The problem: a misspelt role silently enforced nothing. For example, `admin` looks right but the Admin's role id is `doctor`.
- Start-up now refuses any value that is not one of `doctor`, `senior_doctor`, `junior_doctor` or `nurse`. The message names the unknown value and says the Admin's role id is `doctor`.
- The check uses the server's own role list (`identity.ROLE_LABELS`). It is case-sensitive, so `Doctor` and short names like `senior` are refused.

## 3. Migration 0014 (`0014_auth_phase2`, after `0013_recent_patients`)

**New tables**, each with `tenant_id` and tenant row-level security enabled, forced, with one tenant policy (like 0013):
- `mfa_factors`
- `mfa_backup_codes`
- `password_reset_codes`
- `login_throttle`

**Changes to `user_sessions`**
- New column `reauth_at`.
- The `revoked_reason` CHECK gains `mfa_reset`.

**Downgrade** removes all of the above. The constraint is restored `NOT VALID`, so rows already ended as `mfa_reset` don't block it.

**Mirrored in**
- the clinical `schema.sql`;
- the SQLAlchemy models (SQLite gets `reauth_at` through `register_columns`);
- the migration pins in `test_clinical_db_review.py`, `test_phase4_rls.py` and `tools/migrate_sqlite.py`.

**Grants:** the restricted application login gets SELECT, INSERT and UPDATE on the new tables, and no DELETE in production, through the existing `provision_app_role`. A used or reset row is therefore marked, never deleted.

**Migration of existing data:** `tools/migrate_sqlite.py` copies the new tables like the others. MFA seeds stay readable only with the same `MFA_ENCRYPTION_KEY`.

## 4. Security decisions taken (for review)

| # | Decision | Why |
|---|---|---|
| 1 | All new controls default to off or log | No staff member can be locked out by deploying this. |
| 2 | Under `enforce`, an unenrolled member of a required role sets up the authenticator right after the right password | The usual first-login enrolment. Risk: whoever holds that person's password at that moment can enrol their own phone. Mitigation: run `log` first and have staff enrol voluntarily, then switch to `enforce`. **Needs lead approval.** |
| 3 | A new permission `manage_accounts` (Admin only); an Admin may reset another Admin, never themselves | An earlier decision said only the lead adds permissions, and this task asked for Admin authorization. Admin-to-Admin reset keeps a single locked-out Admin recoverable. Since the review, no single Admin can do both recovery steps for one person within 24 hours (section 2.8, H2). **Needs lead approval.** |
| 4 | An Admin MFA reset revokes the person's sessions | Required by the roadmap (C2). Note: the Phase 2 session decision of 15 Dec said "no Admin endpoints to revoke other users' sessions"; this is the specific recovery exception the approved roadmap asks for. |
| 5 | A separate `MFA_ENCRYPTION_KEY` rather than reusing `FILE_ENCRYPTION_KEY` | Separate blast radius and rotation. Same format and rotation pattern. |
| 6 | Re-authentication is by password only | The roadmap's "later MFA step-up" is not in Phase 2. |
| 7 | Failed reset-code uses and failed MFA codes go to the security log, not the audit chain | Keeps the Phase 5 audit decision. Successes are audited. |
| 8 | The pending sign-in step and the seed during setup live in the signed (not encrypted) session cookie | The cookie is HttpOnly and the seed is being shown to its owner at that moment anyway. No server state for half-finished sign-ins. |
| 9 | Throttle rows are never deleted by the app | The production login has no DELETE. Junk names add small, inert rows; `purge_ended_sessions` does not yet remove them (section 8). |
| 10 | The separation window is 24 hours and is enforced in the app, with no schema change (H2) | Long enough that one Admin cannot finish a takeover in one sitting; short enough not to block normal recovery. A hospital with a single Admin has the server operator do the second step: `python -m app.reset_mfa <user_id>` for the authenticator, or `python -m app.set_password <user_id>` for the password. **The 24-hour window needs lead approval.** |
| 11 | Reset codes for staff without an authenticator stay a single-Admin action (M-A). **Superseded on 29 December 2026: the operator issues them, section 2.3** | Unchanged until the lead decides; see section 2.3 for the risk and the options. **Pending lead decision.** |

## 5. Files changed

**New**
- Migration: `backend/alembic/sql/0014_auth_phase2.sql`, `backend/alembic/versions/0014_auth_phase2.py`.
- Backend services: `backend/app/services/mfa.py`, `password_reset.py`, `breached_passwords.py`.
- Backend routes and tools: `backend/app/routes/accounts.py`, `backend/app/reset_mfa.py`.
- Frontend: `frontend/src/components/AccountSecurity.tsx`.
- Tests: `backend/tests/test_phase2_mfa_and_accounts.py`.

**Changed, backend**
- `app/config.py`: new settings and start-up checks.
- `app/main.py`: public paths; a session without a session id is no longer cleared, so the pending step survives.
- `app/models.py`, `app/routes/__init__.py`, `app/routes/auth.py`.
- `app/routes/hospital.py`, `app/routes/platform.py`: re-authentication on reset and credits.
- `app/services/auth.py`: screening, re-authentication, password change, keeping the current session on revoke.
- `app/services/file_crypto.py`: generic key loader.
- `app/services/identity.py`: `manage_accounts`.
- `app/services/login_limits.py`, `app/services/security_events.py` (adds `admin_separation_refused`; account events can name the acting staff member as `actor`).
- Review fixes: `app/routes/auth.py` and `app/services/mfa.py` (H1), `app/routes/accounts.py` (H2), `app/config.py` (M1).
- `tools/migrate_sqlite.py`.

**Changed, tests**
- `test_aud20_login_lock_eviction.py`: the in-memory eviction checks were replaced by checks on the database store. The protection itself (junk names cannot remove a lock) is still tested.
- `test_phase2_auth.py`: re-authentication added before workspace reset; Admin now has 11 actions.
- `test_role_permissions.py`, `test_single_doctor.py`: `manage_accounts` added.
- `test_patient_scope.py`: `accounts` is a hospital-level module.
- `test_clinical_db_review.py`, `test_phase4_rls.py`: migration head `0014`.

**Changed, frontend:** `api.ts`, `components/SignIn.tsx`, `components/Chrome.tsx`, `components/Shell.tsx`, `pages/Staff.tsx`. The review fix H1 adds the current-code field in `components/AccountSecurity.tsx` and sends it from `api.ts`.

**Changed, docs:** `README.md` (including the H1 current-code rule and the H2 separation rule), `backend/.env.example`, `docs/postgresql/clinical-db/schema.sql`.

**Not touched:** the Phase 3 and 4 items (sessions panel, role-change revocation, `__Host-` cookies, passkeys, pepper, SIEM, ABAC, WAF), the CSRF, RLS and audit-chain mechanisms, unrelated features, the original security assessment and the combined PDF.

## 6. New tests (`test_phase2_mfa_and_accounts.py`, 57 tests: 44 original + 13 for the review fixes)

| Area | What is tested |
|---|---|
| TOTP | RFC 6238 vectors; accepted steps; encryption and binding to the person |
| Enrolment and sign-in | Enrolment needs re-authentication and a right code; sign-in only with a right code; replay refused; a simultaneous double use signs in once |
| Backup codes | Single use; stored as hashes; new set retires the old |
| Throttling of codes | Code guessing is throttled; the pending step expires |
| Rollout | `off`, `log` and `enforce` by role; start-up refuses a bad mode or a missing key |
| Recovery | Admin MFA reset revokes all sessions and is audited; self-reset and non-Admin refused; operator command line |
| Password change | Current password required; other sessions revoked, this one kept; policy applies; not for the header identity; guessing throttled |
| Reset codes | Single use; ends sessions; audited without the code; hash only; 15-minute expiry; uniform refusal and security log; new code retires old; refused password does not spend the code; Admin only, not self, needs re-authentication; race has one winner |
| Breached passwords | List lookup is exact; `off`, `log` and `enforce` on password change; command line and reset code covered; missing file never blocks |
| Re-authentication | Needed and expires after 5 minutes; bound to one session; never widens a role; forged headers ignored |
| Shared throttle | Two separate processes share one limit; a cooldown outlives the process that set it; tenant stamped |
| H1 (review fix) | Replacing needs a current code: none, empty or wrong refused (and logged); a right one works once; the old authenticator stops working. A backup code also proves it and is spent. New backup codes need a code. The recent password is still required. Guessing is throttled. A setup started before enrolment in another session cannot replace it, and neither can a sign-in setup |
| H2 (review fix) | Reset then code refused for the same Admin and logged with the person and the acting Admin (no code in the log), nothing written, another Admin allowed; code then reset refused, the reverse allowed for another Admin; repeating one step allowed; Admin-to-Admin same rule; the window ends after 24 hours (both kinds); both steps sent at once never both succeed |
| M1 (review fix) | All four real role ids accepted; `admin`, `Doctor` and `senior` refused with a message naming the value and `doctor` |
| Existing test changed | `test_new_backup_codes_retire_the_old_ones` now sends a current (backup) code, as H1 requires |

Existing generic tests also cover the new tables. `test_phase4_rls.py` checks every tenant table for forced row-level security, blocked cross-hospital reads and writes, and no DELETE for the production login.

## 7. Test results (actually run on 23 December 2026)

Environment: Python 3.11.9 with the pinned `requirements.txt` versions, and PostgreSQL 18 in Docker. CI uses Python 3.13.

| Suite | Result |
|---|---|
| New Phase 2 tests, SQLite | 44 passed |
| Focused auth tests (Phase 1, Phase 2, AUD-20, session tests), PostgreSQL plain schema | 190 passed |
| Same focused tests, PostgreSQL clinical schema | 190 passed |
| Full backend suite, SQLite (final run) | **1970 passed, 0 failed**, 60 skipped |
| Full backend suite, SQLite (first run) | 2 failed: (a) `test_patient_scope` pinned module list, fixed by adding `accounts`; (b) `test_phase7_storage::test_upload_and_download_through_the_routes_with_object_storage`, which passed alone, in its file and in the final full run. Intermittent; cause not found. |
| CI clinical-schema smoke tests | **68 passed, 0 failed** |
| Phase 1, Phase 2 and AUD-20 tests as the restricted application login (RLS) | **84 passed, 0 failed** |
| Full backend suite, PostgreSQL clinical schema | 2015 passed, **5 failed**: the same 5 failures as before Phase 1 (`test_f09_discharge` ×2, `test_f13_leakage` ×2, `test_f16_timeline`), documented in the Phase 1 report as failing on the unchanged base commit |
| CI restricted-login job (CI's 14 files as `medibytes_app_demo`, RLS), rerun with nothing else running | **434 passed, 0 failed**, 5 skipped |
| Full backend suite, PostgreSQL plain schema, rerun with nothing else running | **1971 passed, 0 failed**, 59 skipped |
| First runs of those two, while the full SQLite suite ran at the same time on this machine | Plain: 2 failed (`test_patient_scope`, then fixed; `test_aud05_sqlite_production`, which passed alone). Restricted: 1 failed (`test_simultaneous_wrong_attempts_from_one_trusted_browser`, which passed 3 out of 3 times alone). Both are timing-sensitive under CPU load; both passed in the reruns above. |
| Frontend `tsc --noEmit` and `npm run build` | Succeeded (only the existing chunk-size warning) |

**After the review fixes (H1, H2, M1), all run again on 23 December 2026:**

| Suite | Result |
|---|---|
| Phase 2 test file (57 tests), SQLite, three runs in a row | **57 passed** each time |
| Focused auth tests (Phase 1, Phase 2, AUD-20, session tests), PostgreSQL plain schema | **203 passed, 0 failed** |
| Same focused tests, PostgreSQL clinical schema | **203 passed, 0 failed** |
| Phase 1, Phase 2 and AUD-20 tests as the restricted application login (RLS, no DELETE), run twice | **97 passed, 0 failed** both times |
| H2 separation tests as the restricted login, five runs in a row | 5 passed each time |
| H2 race test with the lock disabled (mutation check, temporary plugin outside the repository) | Failed 4 out of 6 runs, so the test does detect a missing lock |
| Full backend suite, SQLite | **1983 passed, 0 failed**, 60 skipped |
| Full backend suite, PostgreSQL plain schema | **1984 passed, 0 failed**, 59 skipped |
| CI clinical-schema smoke tests | **68 passed, 0 failed**, 1 skipped |
| CI restricted-login job (CI's 14 files as `medibytes_app_demo`) | **434 passed, 0 failed**, 5 skipped |
| Full backend suite, PostgreSQL clinical schema | 2028 passed, **5 failed**: the same 5 failures as before Phase 1 (`test_f09_discharge` ×2, `test_f13_leakage` ×2, `test_f16_timeline`) |
| Frontend `tsc --noEmit` and `npm run build` | Succeeded (only the existing chunk-size warning) |

The suites ran one after another, never in parallel, to avoid the load-related timing failures seen earlier.

**After the final-review follow-ups (M-A and L-5 documentation; L-2: the acting Admin added to `admin_separation_refused`), 23 December 2026:**

| Suite | Result |
|---|---|
| Phase 2 test file (57 tests; the two separation tests now also check the `actor` field and that no reset code is logged), SQLite | **57 passed** |
| Focused auth tests (Phase 1, Phase 2, AUD-20, session tests), SQLite | **202 passed, 0 failed**, 1 skipped (PostgreSQL-only) |
| Full backend suite, SQLite | 1982 passed, **1 failed**: `test_phase2_auth::test_simultaneous_wrong_attempts_from_one_trusted_browser_get_exactly_its_limit`, the timing-sensitive concurrency test that failed once before under load. This run took twice as long as the previous one. The test passed 5 out of 5 times alone, and `test_phase2_auth.py` passed in full (105 passed). It doesn't use the changed code. |

PostgreSQL was not re-run for this round: the code change only adds one field to a log line.

**Not run:**
- The CI "Verify clinical schema and test-data coverage" step.
- GitHub Actions (nothing was pushed).
- A manual browser walkthrough of the new screens. The frontend has no test runner; the screens are covered only by the type check and the build.

## 8. Unresolved risks and limitations

1. **No breached-password list.** Screening is wired in but compares against nothing until the hospital approves a list. HIBP's online API needs hospital approval for an outbound call.
2. **First-login enrolment under `enforce`** (decision 2): a stolen password before enrolment lets the thief enrol. Run `log` first.
3. **Losing `MFA_ENCRYPTION_KEY` disables every authenticator.** Backup codes still work, and Admins can reset. Back the key up separately from the database.
4. **No QR code** at enrolment (manual key or `otpauth://` link).
5. **Throttle rows are never purged** in production (no DELETE). Each junk name adds one small row, and there is no row cap as the in-memory table had. Extending `purge_ended_sessions` to stale `login_throttle` rows and used reset codes is a small follow-up.
6. **Changing `SESSION_SECRET`** resets all throttle counts as well as all sessions.
7. **Busy attempts count:** an attempt refused as busy (503) now counts as a failure. Previously it did not.
8. **MFA-reset revokes sessions** (decision 4) is an exception to the earlier "no Admin revoke" session decision, made because the approved roadmap requires it.
9. **Admin-to-Admin resets** are allowed (decision 3). Since the H2 fix, one Admin can no longer do both recovery steps for the same person within 24 hours. Two Admins acting together still could; that is audited.
10. **No automated UI tests:** the new screens are covered only by the type check and the build.
11. **Intermittent storage test:** `test_phase7_storage` failed once in a full SQLite run and passed in every rerun.
12. **One Admin can sign in as someone with no authenticator** (M-A, section 2.3): a reset code alone is enough. That covers every account while `MFA_MODE=off`. **Closed on 29 December 2026** (section 2.3): refused unless the person has a second factor; the operator issues the code instead.

## 9. Production deployment requirements

1. Run migration `0014_auth_phase2` with the owner login (`MIGRATION_DATABASE_URL`), then re-run `python -m app.provision_db_role` (or the usual provisioning) so the application login gets its grants on the four new tables.
2. Generate `MFA_ENCRYPTION_KEY` (base64 of 32 random bytes) into the secret manager, the same value for every worker, and back it up. Set it **before** switching `MFA_MODE` away from `off`; start-up refuses otherwise.
3. Roll out: `MFA_MODE=log` with `MFA_REQUIRED_ROLES=doctor`; Admins enrol from "Your sign-in". Then `MFA_MODE=enforce`, then add `senior_doctor`, then the remaining roles.
4. Choose and install a breached-password list (`BREACHED_PASSWORDS_FILE`), keep `BREACHED_PASSWORDS_MODE=log` for a period, review the `breached_password` events, then switch to `enforce`.
5. Keep one `SESSION_SECRET` across all workers and replicas; the throttle depends on it. Multiple workers are now safe for throttling.
6. Ensure the platform's log collector keeps `medibytes.security` lines: the new events are `mfa_failed`, `mfa_not_enrolled`, `reset_code_failed`, `breached_password` and `admin_separation_refused`.
7. Brief Admins on the reset-code procedure: verify identity in person, hand over the code in person, and never send it by message. When someone needs both a new authenticator and a new password, a second Admin, or the server operator, does the second step. The operator resets an authenticator with `python -m app.reset_mfa <user_id>` and sets a password with `python -m app.set_password <user_id>`; neither command does the other's job.
8. After deployment, verify on the real HTTPS host:
   - sign-in with a code;
   - the device cookie still set after the code step;
   - the reset-code flow;
   - the re-authentication prompt on workspace reset and credits;
   - `Cache-Control: no-store` on the new endpoints.

**None of these production checks has been done.**

## 10. Needs approval

1. The MFA rollout plan, and the first-login enrolment under `enforce` (decision 2).
2. The `manage_accounts` permission and Admin-to-Admin resets (decision 3), with the 24-hour separation rule (decision 10).
3. Whether a reset code for a clinical account without an authenticator needs a second Admin's approval (M-A, decision 11, section 2.3).
4. MFA reset revoking sessions as an exception to the earlier "no Admin revoke" decision (decision 4).
5. Which breached-password list to use, and any later use of the online HIBP API (an outbound call).
6. Whether clinical sign-offs should also need re-authentication (a clinical-lead decision, out of scope here).
7. Permission to commit and push: given; committed and pushed as `f81b478`.
