# MediBytes – ASVS 5.0 Remediation Progress

| | |
|---|---|
| Project | MediBytes clinical application (`medibytesinternational-netizen/simple-demo`) |
| Reference | `MediBytes_ASVS_5_Authentication_and_Authorization_Assessment` (30 Dec 2026), Sections 4–6 |
| Date | 30 December 2026 |
| Starting point | Branch `feat/audit-improvements`, commit `37aa2c71dece255957e4dd4c06c662ba4a4404d2` |
| State | All changes are local and uncommitted. Nothing was pushed, and no GitHub operation was performed. |
| Prepared for | MediBytes technical lead |

**Summary.** Production now refuses to start without:

- an approved common/breached password list in enforce mode;
- the local demo sign-in switched off.

In production, the operator can no longer choose a staff member's password, and an authenticator reset always needs an identity-check note. Staff are told when someone signs in after a run of failed attempts. Sign-in and account requests refuse unexpected fields. A tracked authorization document now exists, and a test keeps its permission table identical to the code.

An independent review of these changes then found **4 defects**. All 4 are corrected and tested (Section 1a).

Patient-level access (AZ-01) is **still not enforced**: it needs clinical decisions and real assignment data. This progress does **not** amount to ASVS compliance or production sign-off.

---

## 1. What changed, by requirement

| Requirement | What was changed (simple English) | Result |
|---|---|---|
| V6.2.4, V6.2.12 | **Password list checking.** In production, the server refuses to start unless `BREACHED_PASSWORDS_MODE=enforce` and `BREACHED_PASSWORDS_FILE` names a readable, correctly formatted, sorted list of at least 3,000 entries with no repeated entry. The first and the last 3,000 lines are checked. Previously this was only a warning. The operator commands refuse in production on the same terms (Section 1a). An unreadable list in enforce mode refuses the new password instead of skipping the check (this was already the case; now tested). | **Fixed in code; blocked on the list.** No list ships. Production cannot start until an approved, licensed list is supplied (see Section 4). |
| V6.3.4 | **Demo sign-in.** Production refuses to start with `LOCAL_DEMO_LOGIN=1`. Before this, the demo sign-in only refused requests outside development. | Fixed in code |
| V6.4.1, V6.4.6 | **Operator passwords.** In production, `python -m app.set_password` only sets the first Admin's password while nobody has one. Everyone else gets a reset code and chooses their own password. Like the other operator commands, it also refuses to run in production without the approved password list. Development keeps the documented switch. | Fixed in code |
| V6.4.4 | **Identity check on authenticator reset.** In production, an authenticator reset (by an Admin in the app, or by the operator) is refused without an identity-check note of 10–300 characters. | Partly fixed: the note is still free text, because no approved identity-proofing procedure exists to turn into a structured choice |
| V6.3.5 | **Sign-in after failures.** A successful sign-in that follows 3 or more failed password attempts on the account creates an in-app notice for the owner. The count comes from the sign-in throttle, which records each attempt before the password is checked, so no recent failure is missed. It covers the current run of failures (a run ends 15 quiet minutes after its last failure). It works for password-only sign-in and for sign-in finished with an authenticator code, backup code or passkey. A run is reported once; later failures in the same run raise the count of the open notice. Writing the notice can never fail the sign-in. It holds the account and a count only. The threshold and wording are marked PROVISIONAL. Migration `0024` allows the new notice type. | Partly fixed: unusual location or device still cannot be detected, because no IP or device data is stored by decision. Wording awaits hospital approval. |
| V8.2.3 | **Unexpected request fields.** All 13 sign-in and account request models now refuse fields they do not define (422), instead of silently dropping them. The frontend sends exactly these fields (checked in `frontend/src/api.ts` and `AccountSecurity.tsx`). | Partly fixed: clinical request models are unchanged; every client payload must be checked first |
| V8.1.1, V8.1.2, V8.1.3, V8.1.4, V8.3.3 | **New tracked document `docs/security/Authorization_Rules.md`.** It covers: <br>• the role × action matrix generated from `PERMISSIONS` (a test fails if the two differ); <br>• patient-access rules, with AZ-01 marked "Not built"; <br>• break-glass; <br>• a field-level matrix by role and resource; <br>• session age and idle rules; <br>• password re-entry and clinical-signing re-authentication; <br>• contextual factors, with their thresholds, actions and owners; <br>• factors deliberately not collected (IP, device, location); <br>• system subjects. | V8.1.1, V8.1.3, V8.1.4, V8.3.3: documented. V8.1.2: documented, with D-AZ-04 still open. |
| V6.1.2, V6.2.11 | **Hospital words.** Production start-up now warns when `PASSWORD_CONTEXT_WORDS` is empty, so the setting cannot look configured when it is not. Product-name and own-name checks are unchanged. | Blocked on the hospital's word list |
| V6.5.2, V6.5.5 | **Backup codes and TOTP.** Production start-up now warns while legacy 80-bit backup codes or the previous TOTP step are accepted. Defaults are **not** changed: the previous step is an approved roadmap decision, and turning off legacy codes needs staff to regenerate first. | Not changed; decision needed |
| V6.3.3 | **MFA in production.** Reviewed: production already refuses MFA off, missing roles, a missing or past log deadline, or a log period over 14 days. Existing tests cover each case (`test_p4s5_mfa_notices_rollout.py`). | Already enforced in code; deployed value unverified |
| V8.2.2 (AZ-01) | Reviewed. The assignment table, log mode, break-glass and review screen exist, but there is **no authoritative assignment source** and no signed D-AZ-01..04. No enforcement was built or enabled, and no assignments were invented. | **Blocked** (clinical lead and hospital) |
| V6.3.2 | Reviewed. There is **no command to create staff accounts**: the four starter users are the only directory. Skipping or deactivating them in production would leave no one able to sign in, so the seed is unchanged. | **Blocked** (onboarding decision and a user-provisioning command) |
| V6.2.8 | Reviewed. Removing NFKC normalisation would stop some existing passwords from working (those typed with characters NFKC changes). Not changed. | **Decision needed** (D1) |
| V8.4.2 | Reviewed. Account management, demo reset and buying credits already need the password re-entered within 5 minutes. Adding step-up to other Admin pages (audit, insights, registration) would change daily workflow, so it was not added. | Decision needed |
| V8.2.4 | Reviewed. Idle and absolute timeouts and step-up are in place; clinical-signing re-authentication stays off pending D-AZ-14. No IP, location or device data is collected. | Decision needed |

## 1a. Independent review: 4 defects found and corrected

| # | Defect | Correction | Test |
|---|---|---|---|
| 1 | **Operator commands bypassed the password-list rule.** Their production check (`operator_refusal`) did not include the new list check. On a production server with no list, `python -m app.set_password` could set the first Admin's password unscreened. Its docstring wrongly said it ran the same checks as start-up. | `operator_refusal` now also runs `password_list_problems`. This covers `set_password`, `issue_reset_code` and `reset_mfa`. The docstring is corrected. | `test_the_operator_commands_refuse_production_without_the_password_list` (`set_password`: refused before the database is opened or a password is asked for); `test_operator_commands_run_with_safe_production_settings` (`issue_reset_code` and `reset_mfa` run with the list and refuse without it) |
| 2 | **Sign-in notice: duplicates, wrong count, could fail a sign-in.** Every sign-in within 15 minutes of a failure added another notice. The count came from the failed-attempts notice, which keeps adding up until dismissed, so old failures inflated it. The notice was written in the sign-in request, and a database error there failed a sign-in that had succeeded. Failures written in the background could also be missed. | The count is read from the sign-in throttle at the moment the password is accepted, before success clears it. Only attempts from browsers not remembered for the account count; a remembered browser's own typos are its owner's. For a sign-in that needs a second step, the count is carried to that step in the signed session cookie. One notice per run: a later sign-in raises the open notice's count only if more failures came in, and a dismissed notice is followed by a new one only for new failures. Any error in counting or writing is logged without detail and the sign-in goes ahead. | 6 tests: once per run; fewer than 3; switch off; remembered browser (once per run, count raised, new notice after dismissal); authenticator-code step; passkey step; database errors never fail the sign-in |
| 3 | **Migration 0024 could not step down with a notice of the new kind present**, under a migration login that owns the tables but cannot bypass row-level security (as in production). Forced row-level security hid the rows from the delete, so the check change failed and the downgrade rolled back. This was safe, but the downgrade was unusable. The earlier round trip missed it: it ran as superuser on an empty table. | The downgrade lifts `FORCE ROW LEVEL SECURITY` for the delete and restores it, all in the migration's transaction. The application login does not own the table, so row-level security applies to it throughout. Migration 0022 has the same pattern and is **not** changed (separate decision). | `test_migration_0024_steps_down_and_up_with_such_a_notice_under_an_owner_login_without_bypassrls`: upgrade, insert a notice, downgrade (row removed, FORCE restored), upgrade again |
| 4 | **A list made of one repeated entry passed the size check.** The order check allowed equal neighbours. | The order check now refuses repeats. The last 3,000 lines are also checked, by reading only the end of the file. Production lists must be made with `python -m app.build_password_list`, which checks every source line and writes a sorted list without repeats. | `test_a_list_padded_with_one_repeated_entry_is_refused`; `test_a_fault_near_the_end_of_a_long_list_is_refused` (order, repeat and format faults near the end) |

## 2. Files changed

**Application (8):**

- `backend/app/config.py`: production refusals for the password list and the demo sign-in, also for operator commands; new start-up warnings; `password_list_problems`.
- `backend/app/services/breached_passwords.py`: `list_problem` validates format, strict order (no repeats) and size, in the first and last 3,000 lines.
- `backend/app/services/login_limits.py`: `recent_failures`, a read-only count of a user name's attempts in the current throttle run.
- `backend/app/set_password.py`: bootstrap-only in production.
- `backend/app/services/mfa.py`: identity check required in production.
- `backend/app/services/user_notices.py`: `after_failures` notice, one per run, never raising.
- `backend/app/routes/auth.py`: the throttle count is taken at the password step and passed to every sign-in path; strict request models.
- `backend/app/routes/accounts.py`: strict request model.

**Database (2 new, 1 reference updated):**

- `backend/alembic/sql/0024_notice_after_failures.sql` and `backend/alembic/versions/0024_notice_after_failures.py`: the allowed notice kinds. The downgrade first removes notices of the new kind, lifting forced row-level security only for that delete.
- `docs/postgresql/clinical-db/schema.sql`: reference copy updated to match.
- `backend/tools/migrate_sqlite.py`: the SQLite import tool now expects migration head 0024.

**Tests (2 new, 8 updated):**

- New: `backend/tests/test_asvs5_remediation.py` (19 tests, one of them PostgreSQL only) and `backend/tests/test_authorization_rules_doc.py` (2 tests).
- Updated:
  - `tests/helpers.py`: the production fixture now carries a synthetic 3,001-entry password list and the demo sign-in off.
  - `test_asvs_v6_remediation.py` and `test_p4s5_mfa_notices_rollout.py`: the list is now refused, not warned, and the new warnings are expected. The operator-command test's production settings now include the synthetic list, and it also checks that `issue_reset_code` and `reset_mfa` refuse without one.
  - `test_local_demo_login.py`: extra demo sign-in fields are now refused with 422, where before they were ignored.
  - `test_clinical_db_review.py` and `test_phase4_rls.py`: the migration head is now 0024.
  - `test_p4s5_production_startup.py`: the real production start-up test now supplies the synthetic list and the demo sign-in off.
  - `test_phase3_passkeys.py`: one test added for the notice after a passkey sign-in.
  - Each update reflects a stricter rule; no check was removed.

**Documentation (1 new, 1 updated):** `docs/security/Authorization_Rules.md`; `docs/reports/security/MediBytes_Authorization_Phase_7_Final_Security_Review.md` (production checklist: migration head 0024).

## 3. Tests run

| Run | Code version | Result |
|---|---|---|
| New tests, SQLite | final | 12 + 2 passed |
| Production start-up, recovery and notice suites (17 files), SQLite | before the strict-field change | 491 passed, 58 skipped |
| Auth, account, passkey, session, alert and route suites (15 files), SQLite | final, except the demo-login test fix | 604 passed, 1 failed (the demo-login test that expected extra fields to be ignored), 14 skipped. After updating that test: 75 of 75 passed |
| New and affected tests on PostgreSQL 18: plain, clinical schema, restricted login | final | 121 passed in each mode |
| Alembic upgrade → downgrade to base → upgrade, PostgreSQL 18 (Linux) | final | Round trip OK; the new check constraint is present |
| Full Linux CI-equivalent replay | before the review fixes | See Section 3a |
| After the review fixes | final | See Section 3b |

Skipped tests are those that apply only to the other database mode.

### 3a. Regression before the independent review (Linux replay, Python 3.13, PostgreSQL 18)

This is a local replay of the GitHub Actions jobs. It is **not** a GitHub Actions run; nothing was pushed.

| Step | Result (code before the review fixes) |
|---|---|
| Frontend: install, type-check, build (no frontend file changed) | passed |
| SQLite full suite | 2789 passed, 92 skipped, 0 failed |
| PostgreSQL 18 full suite | 2799 passed, 82 skipped, 0 failed |
| Clinical schema smoke | 425 passed, 3 skipped, 0 failed |
| Clinical schema, restricted login (row-level security) | 791 passed, 8 skipped, 0 failed |
| Coverage projection and migration round trip (CI step 5) | **Not completed locally:** killed for lack of memory (exit 137), the same local limit as earlier runs. The migration round trip was run separately and passed (Section 3). |

**The run before this one failed in 3 places, and all 3 are fixed:**

- `test_p4s5_production_startup.py` (2 tests): their production environment lacked the newly required password list.
- `test_clinical_db_review.py::test_migration_tool_refuses_a_database_that_already_holds_a_tenant`: the SQLite import tool still expected migration head 0023.

That earlier run also had one SQLite failure, `test_new_backup_codes_need_a_current_code`. The review examined it: the test and the code it uses were not changed by this work, and no race was found in its logic (the authenticator clock cannot go backwards and the throttle is reset before each test). It passed 25 of 25 separate runs and in the later full runs. The failed run kept no error detail, so the cause is unproven; the likeliest is a brief SQLite lock taken by the background alert writer. Watch it in CI.

### 3b. After the independent review fixes

All on the final code. The Linux runs are a local replay of the GitHub Actions jobs, **not** a GitHub Actions run; nothing was pushed.

| Run | Result |
|---|---|
| Focused tests for the 4 fixes, SQLite (Windows) | 19 passed, 1 skipped (the migration test runs on PostgreSQL only) |
| Password, operator, sign-in, MFA, passkey and notice suites (7 files), PostgreSQL 18 plain | 244 passed, 8 skipped, 1 failed. The failure was `test_operator_commands_run_with_safe_production_settings`: its production settings had no password list, which the operator commands now require (fix 1). The fixture was given the synthetic list, and the test now also checks the refusal without one. Then: 49 passed, 8 skipped on SQLite for the two affected files |
| Same 7 files, clinical schema and restricted login | the same single failure before the fixture update; 252 passed otherwise in each mode |
| Migration 0024 with a notice present, owner login without BYPASSRLS | passed in plain, clinical and restricted runs (upgrade, downgrade removes the row and keeps FORCE, upgrade again) |
| Full replay: frontend install, type-check, build | passed |
| Full replay: SQLite full suite | 2796 passed, 93 skipped, 0 failed |
| Full replay: PostgreSQL 18 full suite | 2806 passed, 82 skipped, 1 failed (see below) |
| Full replay: clinical schema smoke | 425 passed, 3 skipped, 0 failed |
| Full replay: clinical schema, restricted login | 791 passed, 8 skipped, 0 failed |
| Full replay: coverage projection (CI step 5) | **Not completed locally:** killed for lack of memory (exit 137), the same local limit as before |

**PostgreSQL full-suite failures, not caused by these changes.** Two full PostgreSQL runs each had a different single failure:

- `test_phase7_storage.py::test_upload_and_download_through_the_routes_with_object_storage` in the first run.
- `test_s17_integration.py::test_a_dropped_connection_is_a_retry_not_a_send` in the second, where the message was not requeued (`requeued` 0 instead of 1).

Each passed in the other full run, alone on PostgreSQL 18 (3 of 3), and with its whole file (25 and 28 passed). Neither file, nor any code they use (object storage, outbound delivery), is touched by this change set.

**Outbound-delivery failure: cause established.**

- A clock monitor ran beside a third full PostgreSQL run. The Docker VM's wall clock stepped **backwards** 43 times, by 0.047–0.108 s each, about every 30 seconds, and never forwards.
- The tests run on the demo clock, which follows the wall clock. A step landing between queuing a message and delivering it makes the message look not yet due.
- Stepping the clock back 2 s before delivery (a scratch plugin outside the repository) reproduces the exact failure (`test_s17_integration.py:475: assert 0 == 1`). Without the step, the test passes.
- That third full run: 2,807 passed, 82 skipped, 0 failed.

**Object-storage failure: unexplained as of this report.** It did not recur in two later full runs, alone, with its file, or under a jittery clock.

Both causes were later established and fixed. See `docs/reports/security/ASVS_5_Reassessment_v2/`.

## 4. Blocked by external decisions

| Item | Requirement | Needed from | What exactly |
|---|---|---|---|
| Care-team enforcement (AZ-01) | V8.2.2 | Clinical lead, hospital | D-AZ-01 (enforce or sign risk acceptance), D-AZ-02 (authoritative assignment source), D-AZ-03 (outside-team behaviour), D-AZ-04 (Admin clinical access), D-AZ-01a (pilot length), D-AZ-01b (stale feed); real assignment data |
| Approved password list | V6.2.4, V6.2.12 | Licensed list provider, technical lead | An approved, licensed common and breached password list. **Production will not start until it is configured.** If that is not acceptable for the first deployment, the lead must decide explicitly; the code must not be quietly relaxed. "Outdated" is not checked, because no refresh period has been set. |
| Staff onboarding | V6.3.2 | Technical lead, hospital | A user-provisioning command and the real staff list, so that demo starter accounts can be left out of production |
| Identity-proofing procedure | V6.4.4 | Hospital | An approved procedure (for example, badge seen in person) to turn the free-text note into a structured choice |
| Hospital context words | V6.1.2, V6.2.11 | Hospital | The list of hospital name, ward, department and system words |
| NFKC normalisation | V6.2.8 | Technical lead (D1) | Accept as a documented deviation, or approve a migration |
| Legacy backup codes; TOTP previous step | V6.5.2, V6.5.5 | Technical lead | When to turn off legacy codes (after staff regenerate); whether to reopen the approved previous-step window |
| Notice wording and thresholds | V6.3.5, V6.3.7 | Hospital | Approve the text and the provisional threshold (3 failed password attempts in the current throttle run) |
| Admin step-up scope; clinical signing | V8.4.2, V8.2.4 | Technical lead, clinical lead (D-AZ-14) | Which further Admin actions need the password re-entered; whether to switch on clinical-signing re-authentication |
| Strict fields on clinical requests | V8.2.3 | Technical lead | Agree to audit all client payloads before extending `extra="forbid"` beyond sign-in and accounts |

## 5. Needs production verification (not done)

The code checks the following at start-up, but nothing about the deployed host was verified:

- `MFA_MODE` and `MFA_REQUIRED_ROLES`;
- `USER_NOTICES`;
- `LOCAL_DEMO_LOGIN` off;
- `CLINICAL_PG_SCHEMA` and the restricted database login;
- `WEBAUTHN_RP_ID` and origins (hostname still unconfirmed);
- the password list.

Edge/WAF rate limits, server clock sync and sign-in timing on a production-like host were not checked.

## 6. Risks introduced or found

- **Production start depends on the password list.** This is deliberate (fail closed), but a deployment without an approved list will not start.
- **Stricter request validation.** A non-browser client that sends extra fields to sign-in or account endpoints now gets 422. The MediBytes frontend is unaffected.
- **Migration 0024 downgrade.** It deletes notices of the new kind, in every hospital. Take a backup before any downgrade, as for 0018 and 0021. Migration 0022's downgrade has the same row-level-security problem that 0024 had, and is not changed here.
- **Known limits, marked in the code with `shortcut:` comments:**
  - Start-up checks the first and last 3,000 lines of the password list, not the whole file. A full scan takes minutes per billion lines, in every process, at every start. A fault in the middle of the list is not seen at start-up; lists built with `build_password_list` are checked in full when built.
  - A new run of failures that reaches no more failures than a report from the last 30 minutes is not reported again (the owner was just told). The failures of such a run still appear in the owner's separate "failed sign-in attempts" notice, which every failed sign-in on the account updates. Two sign-ins at the same instant can both report.
  - A right password whose second step was never finished stays counted by the throttle, so it can add one to a later count.
  - At the second step, the count travels in the session cookie, signed with the server's signing key so it cannot be altered. It is accepted only as a whole number above 0, and only within the 5-minute window for the second step. The cookie is signed but **not encrypted**. Someone who knows the password but lacks the second factor can decode the cookie and read the recent failed-attempt count without ever finishing sign-in or seeing the notice. Only a count is exposed: no password, code or address.

## 7. Next steps for the technical lead

1. Review this local change set and decide whether to commit it (nothing is committed).
2. Obtain an approved, licensed password list and build it with `python -m app.build_password_list`, or decide explicitly how production may start without one.
3. Take D-AZ-01..04 to the clinical lead and name the assignment source with the hospital.
4. Decide onboarding: a user-provisioning command and leaving demo starter staff out of production.
5. Decide D1 (NFKC), legacy backup codes and the TOTP window, and Admin step-up scope.
6. Get the hospital's context words, identity-proofing procedure and notice wording.
7. Arrange production verification of the settings in Section 5.
