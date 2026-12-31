# MediBytes – Authorization Roadmap Phase 7: Final Security Review

*Prepared 30 December 2026 for the technical lead, the clinical lead and the hospital administrator. Code basis: branch `feat/audit-improvements` at commit **`3347151`**, pushed to `origin` (PR #17, base `database`, mergeable, no conflicts). Verified by GitHub Actions run **52698370596** (all jobs and steps succeeded, coverage included). Nothing has been deployed and no production system was accessed.*

*Update, 30 December 2026 (uncommitted, awaiting review):* N1 and N2 are fixed in code with tests (Section 10.1). The AZ-01 design and decision request is in `MediBytes_AZ-01_Care_Team_Enforcement_Design.md`. A reproducible load tool was added and run locally (Section 10.3); the phase-by-phase audit is in Section 12. These changes are **not committed, not in CI, and not deployed**; their test evidence is local (Section 5.5).*

## 1. Verdict

**Technically complete; not ready for sign-off.**

- Every finding that can be closed in code without a pending decision is closed and tested; the final commit passes the full CI workflow (Section 5.1).
- The roadmap's completion rule is "no open High or Medium findings, lead and clinical sign-off recorded". It is **not met**:
  - **AZ-01 (High)** stays open by decision: care-team access is log-only.
  - **No decision has a signed record.** Every decision in Section 3 was communicated through the developer on behalf of a lead; none is signed by the approving role (Section 3, "Evidence").
  - **Production verification has not been done**: no access to the deployed system was available (Section 7).
- Two Low-severity monitoring weaknesses found in the closure review (N1, N2) are **fixed in the uncommitted changes** (Section 10.1). Whether their alerts reach a person depends on log collection and notification, which are **not configured or verified** (T7).
- **Scalability is unproven at hospital scale:** a load tool now exists and was run on a developer laptop only (Section 10.3); no staging run has been done, and the acceptance thresholds are for the technical lead to set.
- The closure checklist in Section 9 lists every outstanding item, its approver, the evidence needed and whether it blocks production use.

## 2. Finding status

| ID | Severity | Status | Where it was closed, or why it is open | Tests (in `backend/tests/`) |
|---|---|---|---|---|
| AZ-01 | High | **Open (deferred by decision)** | Care-team access is log-only (`CARE_TEAM_MODE` off or log; start-up refuses anything else). Enforcement needs D-AZ-01 (reversing the 15 Dec 2026 "no care-team restriction" decision), D-AZ-02 assignment data, D-AZ-03, D-AZ-04, a log-mode pilot and clinical approval; the enforcing code is **not built** (Section 10). | `test_phase4_care_team.py` (log mode only) |
| AZ-02 | High | Closed | Senior Doctor and Admin recovery by operator command only (D-AZ-06), audited with reason, operator and server account; browser recovery refused; tenant-filtered directory. | `test_az02_operator_recovery.py`, `test_az02_two_hospitals.py`, `test_reset_code_takeover.py` |
| AZ-03 | Medium | Closed | A rejected draft is final (409), recorded as a refusal. | `test_az03_rejected_draft_final.py` |
| AZ-04 | Medium | Closed | Lab values from a non-clinical upload are held unconfirmed until a doctor confirms them (Option B). | `test_az04_lab_unconfirmed.py` |
| AZ-05 | Medium | Closed | Every break-glass declaration is listed for the Admin's review with the reads made under it, flagged overdue after 24 h (D-AZ-15), reviewed once and never by its declarer, audited; each declaration alerts. The frequency alert (`break_glass_frequency`, log only, per person per window) is built and **off by default** (`SECURITY_ALERT_BREAK_GLASS_COUNT=0`); the communicated value is 3 in 24 hours, set per deployment. The review is API-only (Section 10). | `test_az05_az06_read_trail.py`, `test_phase4_care_team.py`, `test_phase4_security_alerts.py` |
| AZ-06 | Medium | Closed | `patient_reads` (D-AZ-09) records person, patient, route template, minute and break-glass id for every request naming a patient; append-only for the application login; kept on purge; no IP or User-Agent; never *refuses* a request, but it writes inside the request and can *delay* it by up to the 30-second pool timeout when the connection pool is exhausted (Section 10.2). A failed write leaves no record of which read was lost (N2). Retention is undecided (Section 9). | `test_az05_az06_read_trail.py` |
| AZ-07, AZ-08 | Low | Closed | Billing is Admin-only on dashboards, notes, timeline and AI context. | `test_authz_phase2.py`, `test_aud07_billing_audit_access.py` |
| AZ-09 | Low | Closed | Cancelling a clinical task needs the task manager or a reason (D-AZ-10). | `test_az09_task_cancel.py` |
| AZ-10 | Low | Closed | Tasks can be given to a registered staff member by user id; name and role come from this hospital's active staff record; unknown, inactive and other-hospital ids are refused; a different name or role in the same request is refused. External names (a pharmacist) are still accepted; who may work a task is unchanged (by role), per D-AZ-16. The Tasks page loads its list from `GET /api/task-assignees` and sends the user id. | `test_az10_daz14_assignment_and_reauth.py` |
| AZ-11, AZ-12, AZ-14, AZ-17, AZ-18, AZ-21 | Low/Info | Closed | Phase 3. | `test_az11_patient_context.py`, `test_az12_no_patient_selected.py`, `test_phase2_auth.py` and `test_aud05_sqlite_production.py` (AZ-14), `test_az17_directory_reload.py`, `test_az18_event_references.py`, `test_az21_reset_tenant.py` |
| AZ-13 | Low | Closed | Draft edit and reject take a row lock. | `test_az03_rejected_draft_final.py`, `test_audit_round2_fixes.py` |
| AZ-15, AZ-19 | Low/Info | Closed | Phase 2 and D-AZ-12. | `test_role_permissions.py`, `test_authz_phase2.py`, `test_phase6_role_route_matrix.py` |
| AZ-16 | Low | Closed | Refusals logged as `access_denied`. | `test_authz_policy.py`, `test_route_authorization.py`, `test_phase6_role_route_matrix.py` |
| AZ-20 | Info | Closed | Housekeeping; D-AZ-13 communicated as "no two-person rule for now". | `test_role_access_security.py` |

"Closed" means closed in code and covered by the tests named, which pass in run 52698370596. It does not mean the underlying decision is signed (Section 3).

## 3. Decisions and their evidence

**Evidence standard used here.** A decision counts as *signed* only when the approving role has named and dated it in a written record. None has been, so every decision below is either *communicated* (implemented on the developer's instruction, which was given on behalf of a lead) or *open*. The roadmap (Section 9 of the assessment) names no owner per decision; the approvers below are the roles the roadmap assigns to the relevant phase, and are proposals until the leads confirm them.

| Decision | What was communicated | Proposed approver | Evidence on record | Status |
|---|---|---|---|---|
| D-AZ-05 MFA enforced in production | a) every role | Technical lead | Implemented (start-up refuses otherwise); no signed record found in the repository | Communicated, unsigned |
| D-AZ-06 privileged recovery | b) operator command for Senior and Admin | Technical lead | Implemented; no signed record found in the repository | Communicated, unsigned |
| D-AZ-07 `USER_NOTICES` in production | a) on | Technical lead; wording by the hospital | Implemented; the notice **wording** is not approved (Section 9, H1) | Communicated, unsigned |
| D-AZ-08 lab auto-commit | Option B (held unconfirmed) | Clinical lead | Implemented; no signed record found in the repository | Communicated, unsigned |
| D-AZ-10 task cancel | b) assignee with a reason | Clinical lead | Implemented; no signed record found in the repository | Communicated, unsigned |
| D-AZ-11 missing patient header | a) 400 in clinical mode | Technical lead | Implemented; no signed record found in the repository | Communicated, unsigned |
| D-AZ-12 permissions (six sub-decisions) | Recommended options | Technical lead (1a, 1b, 4, 5, 6); clinical lead (2, 3) | `MediBytes_Authorization_Phase_2_Lead_Decisions.md`: options ticked, "approval communicated by the user on behalf of" each lead; **signature table blank**. That file is not committed to the repository. | Communicated, unsigned |
| D-AZ-09 read trail | c) new table; retention none until the hospital sets a policy | Technical lead; retention by the hospital | Communicated in the development session of 30 Dec 2026; not signed | Communicated, unsigned; retention **open** |
| D-AZ-13 two-person rule | None for now | Clinical lead (the roadmap assumes no default) | Communicated 30 Dec 2026; not signed | Communicated, unsigned |
| D-AZ-14 re-entry before signing | b) F9 signing and medicine orders, 5 minutes | Clinical lead | Communicated 30 Dec 2026. Built **off** (`REAUTH_CLINICAL_SIGNING=off`); must not be switched on without recorded clinical approval | Communicated, unsigned; switch-on **open** |
| D-AZ-14 scope: discharge form | Not decided | Clinical lead | Technical assessment only (Section 4) | **Open** |
| D-AZ-15 break-glass review | The Admin, within 24 hours | Clinical lead and hospital (the roadmap recommends a *named* reviewer) | Communicated 30 Dec 2026; no named person | Communicated, unsigned |
| D-AZ-16 task assignment (new) | User id for registered staff; role-based working and external names kept | Clinical lead | Communicated 30 Dec 2026 | Communicated, unsigned |
| Break-glass frequency threshold | 3 per person in 24 h, log only, off by default | Technical lead and clinical lead | Communicated 30 Dec 2026 | Communicated, unsigned; per-deployment switch-on **open** |
| D-AZ-01, 02, 03, 04 | Not decided | Clinical lead (01, 03, 04); hospital (02 data source) | None | **Open** |

**Discharge form question (D-AZ-14 scope).** `POST /api/discharge/report` stores the generated printable discharge form as an *approved* event and a *confirmed* document under the doctor who generated it. It assembles notes already signed, adds no new clinical content, does not discharge the patient (signing the F9 summary does), and leaves the signature to the doctor's hand on the printed copy. Technical assessment: not clinical signing. **Unchanged.** If the clinical lead decides it must require password re-entry, the change is one dependency on that route, `Depends(auth.require_password_for_clinical_signing)` after `require("discharge_report")`, under the same off-by-default setting.

## 4. Changes in the final commits

Phase 5 and 6 (`fed8cca`), Linux test fixes (`5d5ad03`), remaining items (`ddabed9`), test race fix (`3347151`).

- **Migration `0021_patient_reads`:** `patient_reads` (forced row-level security, tenant policy, minute check); `reviewed_by` / `reviewed_at` on `break_glass_access`.
- **Grants:** `patient_reads` joins `db_roles.FIXED_TABLES`: the application login gets SELECT and INSERT only; production refuses a login that could UPDATE, DELETE or TRUNCATE it.
- **Read trail and review:** `services/read_trail.py`, written from the patient gate; `GET /api/care-team/review` includes `break_glass`; `POST /api/care-team/break-glass/{id}/review`; the purge keeps the read trail.
- **Break-glass frequency alert:** `security_alerts.break_glass` counts declarations per person in the shared counters and writes one `break_glass_frequency` alert per window; off by default (`SECURITY_ALERT_BREAK_GLASS_COUNT=0`, window `SECURITY_ALERT_BREAK_GLASS_WINDOW_SECONDS=86400`). Migration `0022_break_glass_frequency` lets the clinical schema's counter table accept the two new rule names (without it the rule failed silently there).
- **AZ-10:** `assignee_user_id` on `POST /api/tasks` and `POST /api/tasks/{id}/assign`, checked against `identity.DIRECTORY` and an active users row of this hospital (`_active_here`, explicit hospital filter); `assigned_user_id` stored (migration `0023_task_assigned_user`, foreign key to this hospital's `users`) and audited. `GET /api/task-assignees` (`manage_task`, hospital-level so no patient read is recorded) returns id, name and role of active task-role staff; `/api/users` stays Admin-only (D-AZ-12). Task working rules unchanged.
- **D-AZ-14 (off):** `auth.require_password_for_clinical_signing` reuses the existing server-side 5-minute re-entry (`/api/auth/reauth`, throttled, kept on the session row); applied to F9 draft approval and `POST /api/medications/orders`, after the role check. A wrong re-entered password writes a `reauth_failed` security event (account and status only). Start-up refuses a value other than off or on. The frontend's existing password prompt handles it.
- **Tests:** `test_az05_az06_read_trail.py`, `test_phase6_role_route_matrix.py`, `test_az10_daz14_assignment_and_reauth.py` (all in the clinical and restricted CI jobs); new cases in `test_phase4_security_alerts.py`; `test_audit_round2_fixes.py` race fixed (Section 5.2).
- **Reference schema:** `docs/postgresql/clinical-db/schema.sql` follows 0022 and 0023 (used by the CI coverage step).
- **Frontend:** only the Tasks page and the offline preview's stand-in list. The break-glass and care-team reviews have no screen.
- **Unchanged security behaviour:** no access control was loosened; `CARE_TEAM_MODE` still cannot enforce; `REAUTH_CLINICAL_SIGNING` defaults to off; the frequency alert defaults to off.

**Uncommitted changes of 30 Dec 2026 (awaiting review; no migration):**

- `backend/app/services/security_alerts.py`: N1 worker (per-second merge per subject, `MAX_PENDING`, retries, `alert_events_dropped` / `alert_detection_error`, worker restart, `flush()` waits for in-flight work); job functions take a merged count `n` and let database errors reach the worker; `read_trail_failed()` in-memory alert (N2); `_write` never raises.
- `backend/app/services/user_notices.py`: `suspicious()` replaced by `add_suspicious(user_id, kind, n)`, which raises on a database error so the worker can retry. Its only caller was the alert worker.
- `backend/app/services/read_trail.py`: the failure event carries the error class; documentation of the delay and the limits.
- `backend/app/services/security_events.py`: `read_trail_failed` events feed `security_alerts.read_trail_failed`.
- `backend/app/config.py`: `SECURITY_ALERT_READ_TRAIL_FAILURES` (provisional 1) and `SECURITY_ALERT_READ_TRAIL_WINDOW_SECONDS` (300); `DATABASE_MAX_OVERFLOW` accepts 0 (it used to fall back to 10).
- `backend/tools/load_patient_reads.py` (new): the load tool (Section 10.3).
- Tests: `test_phase4_security_alerts.py` (6 new N1 tests; 3 assertions adjusted to the merged count: an alert now reports the true total at the time it fired, which can exceed the threshold); `test_az05_az06_read_trail.py` (7 new N2 tests). One of them makes the **database itself** refuse the insert (an SQLite trigger), through the real `_insert`; SQLite only, because the restricted PostgreSQL login cannot create triggers. The other database-unavailable and pool-timeout cases are simulated by making `_insert` raise the exception SQLAlchemy raises; a real pool timeout was not produced (Section 10.3).
- `.github/workflows/ci.yml`: `test_phase4_security_alerts.py` added to both clinical-schema jobs, because the clinical counter table's rule check has hidden alert failures before (migration 0022).
- `README.md`, `backend/.env.example`: alert delivery limits and the new settings.
- `docs/reports/security/MediBytes_AZ-01_Care_Team_Enforcement_Design.md` (new): AZ-01 design and decision request.

## 5. Test evidence

### 5.1 Authoritative: GitHub Actions run 52698370596 on `3347151`

| Job / step | Result |
|---|---|
| Frontend: install, type-check and build | success |
| Backend tests on SQLite | 2749 passed, 92 skipped |
| Backend tests on PostgreSQL 18 | 2760 passed, 81 skipped |
| Clinical schema app smoke tests | 394 passed, 2 skipped |
| Clinical schema as the restricted application login (row-level security) | 759 passed, 7 skipped |
| Verify clinical schema and test-data coverage (includes the Alembic upgrade, downgrade and upgrade) | success |
| Run conclusion | **success**, every job and step |

### 5.2 Earlier failed run and its correction

**Run 52696158815 on `ddabed9`: failed.** Frontend and backend SQLite passed. "Backend tests on PostgreSQL 18": 2759 passed, 81 skipped, **1 failed**: `test_audit_round2_fixes.py::test_no_request_connection_is_held_while_counting`. The clinical, restricted and coverage steps were therefore skipped.

- **Cause:** a timing race in the test. It reads the process-wide count of checked-out connections, and the suspicious-login detector's own background thread could hold a connection at that moment. The code the test exercises was not changed by `ddabed9`.
- **Reproduced** locally on PostgreSQL 18 before the fix: 1 failure in 12 runs.
- **Correction (`3347151`, test only):** that test switches the detector's rules off and waits for its queue, so only a request's connection can be counted. The assertion is unchanged. Afterwards: 12 of 12 local runs passed, the file passed on SQLite and PostgreSQL, and run 52698370596 passed.

### 5.3 Supporting local evidence (not CI)

| Run | Result |
|---|---|
| Rebased Phases 1–4, SQLite, 50 affected files | 1291 passed, 64 skipped, 0 failed |
| Rebased Phases 1–4, PostgreSQL clinical / restricted, 53 files | 1400 passed, 6 skipped, 16 failed / 1406 passed, 6 skipped, 10 failed. 6 date-dependent tests passed on rerun; the 10 `test_local_demo_login.py` cases were fixed in the test (Section 6). |
| Phase 5 and 6, PostgreSQL plain / clinical / restricted (final combined run) | 715 passed, 36 skipped / 749 passed, 2 skipped / 749 passed, 2 skipped |
| Linux replay before `5d5ad03` | Found 2 test-only failures (`test_aud19_docs_and_container.py`, `test_az05_az06_read_trail.py` minute boundary), fixed in `5d5ad03`; GitHub Actions run 52679545348 on `5d5ad03` succeeded |
| Frequency alert, AZ-10, D-AZ-14: PostgreSQL 18 plain / clinical / restricted, focused files | 333 passed, 35 skipped / 368 passed / 368 passed |
| Local Linux replay of the whole workflow on the pre-commit tree (Python 3.13, PostgreSQL 18, Node 20) | Same totals as 5.1 for SQLite, PostgreSQL, clinical and restricted; frontend passed; Alembic upgrade, downgrade, upgrade through 0022 and 0023 passed. The coverage step first exposed a missing column in the reference schema (fixed before commit), then was killed for lack of memory in the local Docker VM; it passed in GitHub Actions (5.1). |

### 5.4 Browser check (local only)

Headless Chrome via Playwright against a local server on a scratch SQLite database, test-only passwords, no patient data: **15 of 15 passed.**

- As the Senior, the Tasks page lists the server's active task staff with correct names and roles.
- Assigning sends only the user id, and the task appears with the name and role from the directory.
- An unknown id and an inactive staff member are refused (400), and the inactive one is not listed.
- An external name (pharmacist) is still accepted.
- Junior, Nurse and Admin get 403 on `GET /api/task-assignees` and see no assignment form.
- Console and network: only the expected 401 on `/api/auth/me` before sign-in and the deliberate 400 and 403 probes; no page errors.

This was not run against PostgreSQL or any deployed system.

**Not run:** anything against production; a browser check on PostgreSQL; any load or capacity test (Section 10.3).

### 5.5 Local evidence for the uncommitted changes of 30 Dec 2026 (not CI)

| Run | Result |
|---|---|
| Linux replay of the CI workflow on the working tree (Python 3.13, PostgreSQL 18, Node 20, non-root; the 7 untracked reports excluded) | Frontend: `npm ci`, type-check and build succeeded. SQLite: **2761 passed, 92 skipped, 0 failed**. PostgreSQL 18 plain: **2771 passed, 81 skipped, 1 failed** (see below). Clinical schema: **421 passed, 2 skipped**. Restricted login: **786 passed, 7 skipped** |
| Coverage step in the same replay | **Not completed:** the capture projection was killed for lack of memory (exit 137), as in the earlier local replay; not a test result |
| Alembic round trip, run separately (upgrade head, downgrade base, upgrade head) | Passed; head 0023; the 0022 rule check and the 0023 foreign key present. No migration was added in this pass |
| Focused N1/N2 files on PostgreSQL 18, Windows (`test_phase4_security_alerts.py`, `test_az05_az06_read_trail.py`, `test_audit_round2_fixes.py`, `test_asvs_v6_remediation.py`, `test_p4s5_mfa_notices_rollout.py`, `test_phase4_care_team.py`) | Plain 137 passed, 10 skipped; clinical 146 passed, 1 skipped; restricted 146 passed, 1 skipped |
| `test_phase4_security_alerts.py`, SQLite, 5 repeated runs | 21 of 21 passed each time (no timing flakiness seen) |
| Browser check (headless Chrome, scratch SQLite server, test accounts) | 6 of 6: Junior, Nurse and Senior open the timeline, the patient is shown and `patient_reads` grows; only console message: the expected 401 on `/api/auth/me` before sign-in |
| `git diff --check` | Clean |

The replay tree was exported before two later edits: the removal of one now-unused `import logging` in `user_notices.py`, and a note in the load tool's help text. The affected files were rerun on SQLite afterwards (71 passed, 9 skipped).

**The one PostgreSQL failure:** `test_fix22_referral_delivery.py::test_a_2xx_delivery_marks_the_referral_sent_with_the_real_time`.

- **What it covers:** delivery of a referral to a mock hospital server on 127.0.0.1. No code in that path was changed.
- **The replay's summary filter did not capture the traceback.**
- **Isolated reruns:** 6 of 6 runs of the file passed on PostgreSQL 18 (Windows), plus the Linux rerun recorded in Section 5.6.
- **Cause:** not established. It is reported as a failure, not relabelled.

### 5.6 Linux rerun of the PostgreSQL 18 plain suite (same tree)

| Run | Result |
|---|---|
| Full PostgreSQL 18 plain suite, Linux, Python 3.13, with tracebacks | **2772 passed, 81 skipped, 0 failed** |
| `test_fix22_referral_delivery.py`, 5 further runs | 8 of 8 passed each time |

**Pre-commit investigation of the failure:**

- **Recurrence:** none in 1 full run, 11 file runs and a further 30 file runs on Linux PostgreSQL 18.
- **CI history:** it appears in none of the 13 most recent failed GitHub Actions runs of this repository (each failed on a different test, since fixed).
- **Code path:** the test approves a referral and then delivers it to a mock server on 127.0.0.1. The path touches none of the files changed here.
- **Possible causes, neither proven:**
  - a backward step of the Docker VM's wall clock between approval and delivery, which would make the message look "not yet due" (`next_attempt_at > now` in `outbox.deliver`, both from the advancing demo clock);
  - a delivery that exceeded the 15-second timeout under load.
- **No change made:** without a traceback, a product or test change would be a guess. It stays recorded as an unexplained, non-reproducing failure. The CI run after commit is the authoritative check.

## 6. Known issues

- **`test_local_demo_login.py`:** 10 cases failed in clinical PostgreSQL mode because the test's client sent no `X-Patient-Id` (AZ-12 answered 400 first). Fixed in the test only, as approved; the application is unchanged.
- **Local coverage step:** needs more memory than the local Docker VM offered; it passes in GitHub Actions. Not a product issue.

## 7. Production verification: not performed

No access to the deployed system or its environment was available. The deployment files (`railway.json`, `Dockerfile`, `docker-entrypoint.sh`) set no security settings, so the values come from the hosting environment and **none has been verified**.

Someone with authorized access must confirm, using test accounts and no real patient data:

- `MEDIBYTES_ENV=production`;
- the restricted application login is used: not superuser, no BYPASSRLS, no DELETE, SELECT and INSERT only on `security_rollout` and `patient_reads`;
- `CLINICAL_PG_SCHEMA=1` and migration head `0024_notice_after_failures`;
- `MFA_MODE`: `log` with a deadline no more than 14 days ahead, or `enforce`, for all four roles;
- a valid `MFA_ENCRYPTION_KEY`;
- `USER_NOTICES=on`, after the wording is approved;
- `CARE_TEAM_MODE`: `off` or `log` as agreed;
- `SECURITY_ALERT_BREAK_GLASS_COUNT`: 0 or 3 as agreed;
- `REAUTH_CLINICAL_SIGNING=off` unless clinical approval is recorded;
- the smoke tests in Section 8.

The application refuses to start when most of these are wrong. That refusal is tested, but it is not evidence about the deployed system.

## 8. Production smoke-test plan (test accounts only, no real patient data)

Run on the deployed system after the checks in Section 7, with one test account per role, against a test patient created for the purpose.

| # | As | Do | Expect |
|---|---|---|---|
| 1 | Any role | Sign in with password only, after the MFA deadline (or with `MFA_MODE=enforce`) | Asked to set up or use a second factor |
| 2 | Admin | Open Accounts, try to reset a Senior Doctor's or another Admin's password or authenticator | Refused: "Operator recovery only" |
| 3 | Operator | `python -m app.issue_reset_code <senior test id> --reason ... --operator ...` | Code issued; audit entry names the operator and server account |
| 4 | Nurse, Junior | Open the test patient without `X-Patient-Id` (clinical mode) | 400 "No patient is selected" |
| 5 | Senior, Junior, Nurse | Open the dashboard and the patient's timeline | No claim, revenue or leakage figures; no billing events |
| 6 | Junior | Try `revenue_work`, `manage_accounts`, `sign_discharge` actions | 403, logged as `access_denied` |
| 7 | Nurse | Open the test patient's timeline | One `patient_reads` row for the nurse, patient and route |
| 8 | Junior (with `CARE_TEAM_MODE=log`) | Declare break-glass for the test patient, then open the record | Audited and alerted; reads carry the declaration id |
| 9 | Admin | `GET /api/care-team/review`; review the declaration; review it again | Listed with its reads; first review 200 and audited; second 409 |
| 10 | Operator, connected as the application login | Try `UPDATE patient_reads` and `UPDATE security_rollout` | Permission denied |
| 11 | Any role | Change own password | In-app notice to the owner (`USER_NOTICES=on`) |
| 12 | Admin | Check the audit chain checkpoint export | Verifies with no break |
| 13 | Senior | Open Tasks; assign a task to a test nurse | Staff list from the server; task shows the nurse's name and role |
| 14 | Junior, Nurse, Admin | `GET /api/task-assignees` | 403 |

Record each result with date, tester and commit. Remove the test patient and accounts afterwards through the approved procedure.

## 9. Closure checklist

Status values: **Open** (nothing decided), **Communicated** (implemented on an instruction given through the developer, not signed), **Done** (evidence on record). "Blocks production use" means the system should not be used with real patients until the item is closed or a recorded risk acceptance replaces it.

### Clinical (proposed approver: clinical lead)

| # | Decision required | Evidence required for closure | Status | Blocks production use |
|---|---|---|---|---|
| C1 | AZ-01: D-AZ-01 (limit staff to their patients, reversing the 15 Dec decision), D-AZ-03 (answer outside the care team), D-AZ-04 (Admin scope) — **or** a written acceptance of the AZ-01 risk | Signed decision, or signed risk acceptance by the clinical and technical leads | Open | **Yes for roadmap sign-off** (High finding). Production use only with a signed risk acceptance |
| C2 | D-AZ-14 switch-on: may `REAUTH_CLINICAL_SIGNING=on` be set? | Signed clinical approval naming the date it may be switched on | Open (built, off) | No (off is the safe default) |
| C3 | D-AZ-14 scope: must generating the printable discharge form require password re-entry? | Signed answer; if yes, a code change and its tests | Open | No |
| C4 | Confirm the communicated clinical decisions: D-AZ-08, D-AZ-10, D-AZ-12 (2, 3), D-AZ-13, D-AZ-14 scope, D-AZ-16 | Signature on a decision record (the Lead Decisions report has a blank signature table) | Communicated | **Yes for sign-off** |
| C5 | D-AZ-15: who is the named reviewer of break-glass use, and confirm 24 h | Named person or post, signed | Communicated (role only) | **Yes** if break-glass is used in production |
| C6 | Pilot result for AZ-01 (only if C1 chooses enforcement) | Pilot report with would-deny rate, signed | Open | Only if enforcement is chosen |

### Hospital (proposed approver: hospital administrator, with privacy and IT as the hospital decides)

| # | Decision required | Evidence required for closure | Status | Blocks production use |
|---|---|---|---|---|
| H1 | Approve the in-app notice wording (`backend/app/services/user_notices.py`) | Written approval of the exact text | Open | **Yes** (the rollout runbook forbids deployment until documented) |
| H2 | Custody of `MFA_ENCRYPTION_KEY` (who holds it, backup, rotation) | Written custody procedure | Open | **Yes** (needed to start with MFA on) |
| H3 | Out-of-hours operator for Senior and Admin account recovery | Named on-call post and procedure | Open | **Yes** (otherwise a locked-out Senior or Admin cannot be recovered) |
| H4 | Retention period for `patient_reads` | Written retention policy | Open | Hospital to decide; the table grows without limit until then |
| H5 | D-AZ-02: authoritative source of care-team assignments | Named source and owner | Open | Only if C1 chooses enforcement |
| H6 | Production sign-off | Signature | Open | **Yes** |

### Technical (proposed approver: technical lead)

| # | Decision required | Evidence required for closure | Status | Blocks production use |
|---|---|---|---|---|
| T1 | Confirm the communicated technical decisions: D-AZ-05, 06, 07, 09, 11, D-AZ-12 (1a, 1b, 4, 5, 6), break-glass threshold | Signature on a decision record | Communicated | **Yes for sign-off** |
| T2 | Commit the Lead Decisions report, or move its decision record into the repository | Record in version control | Open (file untracked) | No, but needed for an auditable trail |
| T3 | Per deployment: frequency alert off or 3 | Recorded setting | Open | No |
| T4 | Accept or schedule the operational items O1–O6 and the code recommendations in Section 10.4 | Recorded decision per item | Open | No (none is an authorization bypass) |
| T7 | Monitoring: log collection and notification for `read_trail_failures`, `alert_events_dropped`, `alert_detection_error`, `read_trail_failed` and the raw sign-in and code failure events (N1, N2) | Alert rules in place and a test alert received by a named person | Open | **Recommended blocker**: the code now raises these alerts, but they are log lines; nobody is notified until this is done. Technical lead to confirm |
| T8 | Read-trail load test **on staging** (Section 10.3) against acceptance thresholds set by the technical lead | Staging report against thresholds | Open (tool built; laptop run only) | **Recommended blocker for full-hospital use**; a monitored pilot can run without it. Technical lead to confirm |
| T9 | Review and approve the N1 and N2 code changes (uncommitted), then commit, push and pass CI | Approved diff; CI run | Open (built and tested locally) | No |
| T10 | Confirm or change the provisional read-trail alert threshold (1 failure in 300 s) | Recorded setting | Open | No |
| T11 | Decide whether a durable spool of failed reads is wanted (privacy trade-off, N2) | Recorded decision | Open | No |
| T5 | Merge PR #17 into `database` | Merged PR | Open | Yes for deployment from `database` |
| T6 | Technical sign-off | Signature | Open | **Yes** |

### Production (needs someone with authorized production access)

| # | Item | Evidence required for closure | Status | Blocks production use |
|---|---|---|---|---|
| P1 | Configuration checks (Section 7) | Dated record by a named tester, with the commit deployed | Open | **Yes** |
| P2 | Smoke tests 1–14 (Section 8) | Dated results per test, tester, commit | Open | **Yes** |

## 10. Open technical items, by kind

AZ-01 is the only open finding **from the authorization assessment**. The closure review found two further weaknesses (N1, N2), both Low and in monitoring, not access control. Items from the separate authentication roadmap (for example the ASVS V6 items awaiting decisions) are outside this review.

### 10.1 Security findings

| # | Severity | Finding | Evidence | Status |
|---|---|---|---|---|
| AZ-01 | High | Any signed-in clinical account can open any patient of the hospital (no care-team restriction). | Assessment; `CARE_TEAM_MODE` cannot enforce | Open by decision (C1); enforcing code not built |
| N1 | Low (new) | **Was:** detection and owner notices could be dropped silently by a flood (in-memory queue of 10,000 jobs, `queue.Full` ignored) and were lost on a database error. **Now (uncommitted):** repeats for one subject within a second are merged into one pending count (a flood on one account takes one slot a second); at most `MAX_PENDING` (10,000) entries wait (the limit was **not** raised); a database error is retried three times (0.5, 2 and 5 s) without double counting; every dropped count (queue full, or retries used up) is tallied and written straight to the log as `alert_events_dropped` (severity high, counts by job only, no subject), and failed attempts as `alert_detection_error` (error class only), each at most once a minute; a dead worker is restarted and keeps the pending counts. **Not durable:** pending counts are in process memory and are lost if the process stops; the raw security events are already in the log. | `backend/app/services/security_alerts.py`; tests in `test_phase4_security_alerts.py` (flood merge of 10,000, saturation, outage and recovery, long outage, rate limit, worker restart) | **Fixed in code, local tests only** (Section 5.5); monitoring T7 open |
| N2 | Low (new) | **Was:** a failed read-trail write left one account-only log line and no alert. **Now (uncommitted):** the event carries the error class (`not_recorded:OperationalError`, never the message, patient or route); the first failure in a window (provisional: 1 in 300 s, `SECURITY_ALERT_READ_TRAIL_*`) raises one `read_trail_failures` alert, counted in process memory so it works while the database is down, written straight to the log (no queue, no recursion, never raises). **Still true:** the lost read cannot be reconstructed: no durable spool was added, because it would put patient ids outside the database (a privacy decision for the technical lead and the hospital). | `backend/app/services/read_trail.py`, `security_alerts.read_trail_failed`; tests in `test_az05_az06_read_trail.py` (database unavailable, pool timeout, recovery, broken alert, off switch, threshold) | **Fixed in code (detection), local tests only**; reconstruction not provided by design; monitoring T7 open |

**Delivery guarantees after the N1 and N2 changes (per process, in memory).**

| Guarantee | Holds? |
|---|---|
| The raw security event is written to the log before any counting | Yes (unchanged) |
| A flood on one account is counted, not dropped | Yes: merged per second (test: 10,000 failures, one alert with count 10,000, nothing dropped) |
| Every dropped count is reported | Yes: `alert_events_dropped`, at most once a minute, plus a final report at `flush()` |
| A database outage shorter than about 7.5 s loses nothing | Yes: three retries; the count is applied once (test) |
| No duplicate alert | Yes across workers (the database claim, unchanged); a retry after a failed commit does not double count, because the commit is the last step |
| Survives a worker thread crash | Yes: the next event or `flush()` starts a new worker, which takes the pending counts (test) |
| Survives a process restart | **No.** Pending counts are lost; the raw events are in the log |
| Durable delivery | **No**, and not claimed |
| Notifies a person | **No.** Every alert is a log line; collection and notification (T7) are not configured or verified |
| Patient data or credentials in alerts | No: accounts and name fingerprints only in counting alerts; job names, counts and error class names only in loss and error reports |

During a long outage the single worker waits through each entry's retries (up to 7.5 s an entry), so new entries can reach the 10,000 limit; those are then dropped and reported.

### 10.2 Operational risks

| # | Risk | Evidence | Depends on a decision? |
|---|---|---|---|
| O1 | **The read trail adds work to every patient request**: one break-glass lookup, one insert and a commit, on a second connection from the pool (default 5 + 10 per process, 30-second wait). Under pool exhaustion a patient request waits up to 30 seconds, then proceeds and logs `read_trail_failed`. The patient gate's own `is_browsable` check also opens a separate session. Measured locally only (10.3); cost at hospital scale is unknown. | `read_trail._insert`; `identity.is_browsable`; `db.py` pool settings | No |
| O2 | A load tool exists (`backend/tools/load_patient_reads.py`) but has run on a developer laptop only; no staging run (10.3). | Section 10.3 | No (technical lead sets thresholds) |
| O3 | ~~No alert when read-trail writes keep failing~~: fixed in code (N2); delivery to a person depends on T7. | `security_alerts.read_trail_failed` | No |
| O4 | No deletion mechanism for `patient_reads`; the table grows without limit. | D-AZ-09 | Yes: H4 retention |
| O5 | The break-glass review and the care-team review have no screen (API only), so D-AZ-15's 24-hour review relies on someone calling the API. | Frontend | No |
| O6 | AZ-01 enforcing mode, patient-list filtering and Admin scope are not built. | Code | Yes: C1, H5, C6 |

### 10.3 Read-trail load: evidence and proposed tests

**Behaviour tests (unchanged).** These show behaviour, not capacity:

- one row per person, patient, route and minute, and concurrent break-glass review records one review (`test_az05_az06_read_trail.py`);
- two simultaneous writers on tasks, orders, drafts and referrals (`test_aud09_concurrent_requests.py`);
- the dashboard's statement count does not grow with patients (`test_phase6_perf.py`).

**Load tool (new, uncommitted):** `backend/tools/load_patient_reads.py`.

- It uses only installed dependencies (`httpx`; `psycopg` for its read-only database checks).
- **Scenarios:** browse (random patient, 0.5–2 s pause) and ward-round (every patient in turn, no pause).
- **Sign-in:** the local demo sign-in for local runs, or real test accounts (password from an environment variable) for staging.
- **Measures:** throughput; p50, p95 and p99 latency; status counts; peak database connections; and, from `patient_reads`, reads missing from the trail and duplicate rows.

**Local run, 30 Dec 2026. Developer laptop, not staging, not production capacity.**

- **Environment:** Windows 11 laptop; one uvicorn worker (Python 3.11); PostgreSQL 18 in Docker on the same laptop; clinical schema; restricted application login (`medibytes_app_demo`); default pool (5 + 10).
- **Data and accounts:** 201 patients (1 demo plus 200 synthetic, no real data); 3 demo accounts (Senior, Junior, Nurse) shared by the virtual users.
- **Runs:** 30 s each.
- **Baseline:** `a8f8139`, before the read trail, run the same way.
- **Raw JSON:** kept in the session scratchpad (`load/out`, `load/out2`); not committed.

| Scenario | Build | Requests/s | p50 ms | p95 ms | p99 ms | Errors | Peak DB connections | Trail missing / duplicate |
|---|---|---|---|---|---|---|---|---|
| Browse, 50 users | baseline | 37.9 | 22.8 | 122.4 | 503.8 | 0 | 15 | n/a |
| Browse, 50 users | current | 37.2 | 30.9 | 126.1 | 685.7 | 0 | 15 | 0 / 0 |
| Browse, 100 users | baseline | 71.3 | 69.9 | 284.0 | 828.4 | 0 | 15 | n/a |
| Browse, 100 users | current (2 runs) | 64.1 / 64.7 | 240.1 / 233.7 | 671.5 / 703.0 | 1216 / 1099 | 0 | 15 | 0 / 0 |
| Browse, 200 users | baseline | 75.2 | 1282 | 1855 | 2161 | 0 | 15 | n/a |
| Browse, 200 users | current | 72.5 | 1384 | 1970 | 2264 | 0 | 15 | 0 / 0 |
| Ward round, 50 users | baseline (3 runs) | 83.5 / 94.4 / 91.1 | 582 / 515 / 531 | 854 / 738 / 775 | 999 / 869 / 902 | 0 | 15 | n/a |
| Ward round, 50 users | current (3 runs) | 71.4 / 72.5 / 77.5 | 673 / 656 / 618 | 1040 / 1036 / 960 | 1239 / 1263 / 1144 | 0 | 15 | 0 / 0 |
| Ward round, 50, after preloading 2,000,000 `patient_reads` rows | current | 78.8 | 614 | 919 | 1087 | 0 | 16 | 0 / 0 |
| Browse, 100, after the 2,000,000-row preload | current | 63.8 | 232 | 808 | 1370 | 0 | 15 | 0 / 0 |
| Browse, 50, trail insert slowed by 50 ms (test trigger, verified present) | current | 35.7 | 87.9 | 174.3 | 653.7 | 0 | 15 | 0 / 0 |
| Ward round, 50, trail insert slowed by 50 ms | current | 76.2 | 630 | 946 | 1112 | 0 | 15 | 0 / 0 |
| Ward round, 50, pool 2 + 0 overflow | current | 72.2 | 657 | 1009 | 1239 | 0 | 2 | 0 / 0 |

**What this shows, on this laptop only:**

- **Below saturation (browse, 50 users):** the read trail costs about 8 ms of median latency and no throughput.
- **At saturation (one worker; ward round):** peak throughput is about 18 % lower with the read trail (mean 73.8 against 89.7 requests/s over three runs each). Run-to-run spread was about ±6 %.
- **The trail write is synchronous:** a 50 ms slower insert added about 57 ms to the median request below saturation. A slow database therefore slows every patient request.
- **Table size:** a 2,000,000-row `patient_reads` table made no measurable difference.
- **Process memory** (Windows working set) rose from about 125 MB to 163 MB under load, the same for both builds.
- **No read was missing from the trail and no duplicate row was found**, in any run.
- **Pool of 2 with no overflow:** requests queued for connections but no 30-second pool timeout occurred, so no `read_trail_failed` was produced. The failure path under real pool timeouts is covered only by the simulated test (`test_pool_exhaustion_timeout_is_reported_and_the_read_goes_on`).

**Defect found and fixed:** `DATABASE_MAX_OVERFLOW=0` used to fall back silently to 10, because it was parsed as a positive integer. It now accepts 0 (`config.py`). The first pool run was invalid because of this, and was repeated after the fix.

**Not run (no staging environment available):**

- any staging or production run;
- multiple workers;
- a network between the application and the database;
- a slow database for every query (only the trail insert was slowed);
- read-trail insert latency measured separately on the server;
- an HTTP-level alert flood and a worker restart under load. These are covered by in-process tests instead: flood merge of 10,000 events, saturation, outage and recovery, and worker restart in `test_phase4_security_alerts.py`.

**Staging tests still required** (PostgreSQL 18, clinical schema, restricted login, production worker count and pool settings, synthetic patients and accounts):

1. **Steady state:** concurrent simulated clinicians (for example 50, 100 and 200) each opening patient pages every few seconds across many patients. Measure p50, p95 and p99 latency of patient routes, pool checkouts and waits, `patient_reads` insert time, and any `read_trail_failed`.
2. **Baseline comparison:** the same load on `a8f8139` (before the read trail, added in `fed8cca`), or with the insert stubbed in a test build, to isolate its added latency.
3. **Ward-round burst:** many users opening patients within one minute.
4. **Pool saturation:** concurrency above pool size; confirm whether 30-second waits occur.
5. **Failure injection:** revoke INSERT on `patient_reads`, or lock the table. Requests must still succeed with bounded delay, and every failure must produce `read_trail_failed`.
6. **Table growth:** preload a large `patient_reads` table (size estimated from pilot traffic) and repeat 1, plus the Admin review queue query.
7. **Alert flood (N1):** sustained throttled sign-ins; record queue depth and whether jobs are dropped.

**Acceptance thresholds: proposed, for the technical lead to set** (not agreed):

- zero `read_trail_failed` and zero pool timeouts at expected peak;
- no read missing from the trail;
- patient-route p95 below an agreed budget at expected peak concurrency (for example 1 s);
- added p95 from the read trail no more than an agreed amount (for example 100 ms) against the `a8f8139` baseline on the same hardware;
- `alert_events_dropped` never raised during a sign-in flood at the edge rate limit.

### 10.4 Recommendations

| For | Recommendation | Code change? |
|---|---|---|
| N2, O3 | Configure the log collector or SIEM to notify on `read_trail_failures`, `alert_events_dropped` and `alert_detection_error`, and on any `read_trail_failed`, with counts per hour on an operations dashboard; send a test event and record that it arrived. | No (configuration) |
| N2 | Optional, needs a privacy decision: a durable record of failed reads for replay. Patient ids would then sit outside the database (encrypted local spool, or a retry queue in the database itself). Not built. | Yes, after a decision |
| N1 | ~~Make loss visible~~ and ~~aggregate per subject~~: **done** (uncommitted), as `alert_events_dropped` / `alert_detection_error` and per-second merging. | Done |
| N1 | Treat SIEM rules on the raw security events as the primary detection, the in-app alerts as secondary; rate-limit sign-in at the edge (the WAF runbook). | No (configuration) |
| O1, O2 | Run the load tests in 10.3 before full-hospital use; consider a shorter pool wait for the read-trail connection so a saturated pool costs seconds, not 30. | Test first |

## 11. Approval requests (drafts)

**To the technical lead**

> Subject: MediBytes authorization roadmap: technical sign-off items
>
> The authorization work is on `feat/audit-improvements` at `3347151` (PR #17) and passes CI run 52698370596. Please:
> 1. Confirm, by signature, the decisions implemented on your behalf: D-AZ-05, 06, 07, 09, 11; D-AZ-12 items 1a, 1b, 4, 5, 6; and the break-glass frequency threshold (3 per person in 24 h, off by default).
> 2. Decide whether the Lead Decisions record should be committed to the repository.
> 3. Accept or schedule the operational items O1–O6 and the recommendations in Section 10.4 of the Phase 7 review; confirm whether monitoring (T7) and a read-trail load test (T8) are required before production, and set the load-test acceptance criteria.
> 4. With the clinical lead, either decide AZ-01 or sign a risk acceptance.
> 5. Arrange production verification (Sections 7 and 8) by someone with access.

**To the clinical lead**

> Subject: MediBytes authorization roadmap: clinical decisions needed
>
> Please decide or confirm, in writing:
> 1. AZ-01: should staff be limited to the patients they care for (D-AZ-01, reversing the 15 Dec decision); what should staff see outside their care team (D-AZ-03); which patients may the Admin open (D-AZ-04)? Or sign an acceptance of the current open-access risk.
> 2. D-AZ-14: may password re-entry before discharge signing and medicine orders (5 minutes) be switched on, and from when?
> 3. Should generating the printable discharge form, which is stored as approved under the doctor, also require password re-entry?
> 4. Who, by name or post, reviews break-glass use within 24 hours (D-AZ-15)?
> 5. Confirm by signature the decisions implemented on your behalf: D-AZ-08, D-AZ-10, D-AZ-12 items 2 and 3, D-AZ-13, D-AZ-16.

**To the hospital administrator**

> Subject: MediBytes: hospital approvals needed before go-live
>
> Before MediBytes is used with patients, the hospital needs to provide:
> 1. Approval of the exact wording of the in-app security notices staff receive.
> 2. A custody procedure for the authenticator encryption key: who holds it, where it is backed up, how it is rotated.
> 3. An out-of-hours contact who can recover a locked-out senior doctor or administrator account.
> 4. How long records of who opened which patient record (the read trail) must be kept.
> 5. If care-team restriction is chosen, the authoritative source of staff-to-patient assignments.
> 6. Production sign-off, after the configuration checks and smoke tests are recorded.

## 12. Phase-by-phase audit (30 December 2026)

Classes:

- **Implemented and tested:** code and tests exist, and the tests pass.
- **Implemented, awaiting approval:** built and tested; a decision behind it is communicated but unsigned, or a switch is off pending approval.
- **Technically unresolved:** not built, or not proven.
- **Not applicable:** with the evidence given.

A phase is not marked complete while a High finding in it is open.

| Phase | Scope (assessment Section 6) | Class | Evidence | Complete? |
|---|---|---|---|---|
| 1 Central policy and visibility | AZ-16, AZ-20; `policy.py`; `access_denied`; route guard | Implemented and tested | `test_authz_policy.py`, `test_route_authorization.py`; CI 52698370596 | **Yes** (code); no decision needed |
| 2 RBAC hardening | AZ-07, AZ-08, AZ-15, AZ-19; D-AZ-12 | Implemented, awaiting approval (D-AZ-12 unsigned) | `test_authz_phase2.py`, `test_role_permissions.py`, `test_aud07_billing_audit_access.py` | Code yes; sign-off no (T1, C4) |
| 3 Patient context, tenant, start-up | AZ-11, 12, 14, 17, 18, 21; D-AZ-11 | Implemented, awaiting approval (D-AZ-11 unsigned) | `test_az11_*`, `test_az12_*`, `test_az17_*`, `test_az18_*`, `test_az21_*`, PostgreSQL in 3 modes | Code yes; sign-off no (T1) |
| 4 Sensitive operations | AZ-02, 03, 04, 09, 10, 13; D-AZ-05, 06, 07, 08, 10, 14, 16 | Implemented, awaiting approval. D-AZ-14 is built **off** (C2); the discharge-form scope is open (C3); notice wording is not approved (H1) | `test_az02_*`, `test_az03_*`, `test_az04_*`, `test_az09_*`, `test_az10_daz14_*` | Code yes; sign-off no |
| 5 Care-team ABAC, break-glass, read trail | **AZ-01 (High)**, AZ-05, AZ-06 | AZ-05 and AZ-06 implemented and tested. **AZ-01 technically unresolved**: enforcement not built, blocked on D-AZ-01 to 04, assignment data and a pilot (design: `MediBytes_AZ-01_Care_Team_Enforcement_Design.md`). N2 detection fixed (uncommitted) | `test_az05_az06_read_trail.py`, `test_phase4_care_team.py` (log mode) | **No**: High finding open |
| 6 Testing and validation | Role × route matrix, IDOR/BOLA, BFLA, races, three PostgreSQL modes; performance (this pass) | Matrix and suites implemented and tested in CI. The role × relationship matrix for enforcement is **not written** (no enforcing code). Performance: local laptop evidence only, **no staging run** | `test_phase6_role_route_matrix.py`, CI 52698370596; Section 10.3 | **No**: enforcement tests and staging load test outstanding |
| 7 Final review and production verification | Re-run review; verify production settings; sign-offs | This review is done. Production verification **not performed** (no access); no signatures; AZ-01 open | Sections 7–9 | **No** |

**Overall: the seven phases are not all complete.** Phases 1–4 are complete in code and wait only for signatures. Phase 5 has the open High finding AZ-01. Phase 6 lacks the enforcement matrix and a staging load test. Phase 7 needs production verification and sign-off.

## 13. Security review of the uncommitted diff (30 December 2026)

Reviewed:

- `security_alerts.py`, `read_trail.py`, `security_events.py`, `user_notices.py` and `config.py`;
- the two test files, `ci.yml` and the load tool;
- the connected callers: `login_limits`, `routes/auth.py`, the patient gate and `care_team.break_glass`.

| Check | Result |
|---|---|
| Access control | Unchanged. No route, permission, gate or tenant filter was touched; `CARE_TEAM_MODE` still cannot enforce |
| Patient data in logs | None added: `read_trail_failed` carries the account and an error class; `read_trail_failures` carries counts and class names; loss and error reports carry job names and counts only. Tested (`RAVI`, route and message absent) |
| Secrets in logs | None: error *messages* are never logged, only class names (a database error message can contain a connection string). The load tool reads the password from the environment and never prints it |
| Recursion and self-overload | Reports and the read-trail alert go straight to the logger, never through the queue and never to the database; `_write` and `read_trail_failed` cannot raise |
| Memory bound | At most `MAX_PENDING` (10,000) entries of a few small fields each; tallies are bounded by the number of job kinds and error classes |
| A sign-in flood with random names (distinct subjects) | Fills the 10,000 entries; the rest are dropped and reported (`alert_events_dropped`); raw events remain in the log. Edge rate limiting (WAF runbook) remains the primary control |
| Lock order | `_cv` and `_report_lock` are never held together; the worker's retry sleeps without holding a lock |
| Double counting on retry | Only if a commit succeeds on the server but its acknowledgement is lost. Then a count can be applied twice, which makes an alert fire earlier, never later. Accepted, documented |
| Behaviour change: `DATABASE_MAX_OVERFLOW=0` | Now honoured (it used to give 10). A deployment that set 0 gets a smaller pool after this change: check deployed settings (Section 7) |
| Behaviour change: alert counts | An alert's `count` is the total seen when it fired, which can exceed the threshold under merging. SIEM rules keyed on `count == threshold` would need changing (none is known to exist) |
| Load tool | Its database checks are read-only. Demo sign-in works only on a local development server. The tool must never point at production (stated in its help) |

**Defects found and fixed in this pass:**

1. `DATABASE_MAX_OVERFLOW=0` silently ignored.
2. Merging across seconds would have shifted alert windows. Merging is now per second, caught by an existing test.
3. A stale `_busy` flag could let `flush()` return early after a worker restart. It is now a counter decremented in `finally`.
4. An unused import.

No defect remains open from this review.

## 14. Closure audit (30 December 2026, uncommitted)

This is a read-only audit of authentication, authorization, tenancy, clinical workflows, audit, logging and migrations against the assessments. It found no Critical, High or Medium defects. The Low defects below were fixed, each with a regression test. Nothing here changes a role, a permission, care-team enforcement or `CARE_TEAM_MODE`.

| # | Defect | Fix | Test |
|---|---|---|---|
| D1 | The uvicorn access log stored the client IP, the patient id in the path and the query string | A filter on `uvicorn.access` blanks the client and masks ids after `/patients/`, `/recent-patients/` and `/break-glass/`; a test checks every route with a `{patient_id}` | `test_closure_privacy_logging.py` |
| D2 | A failed auto-commit returned and logged the raw exception text (it can carry SQL; AUD-21) | Only text written for the user is returned, otherwise `GENERIC_ERROR`; the log keeps the class name only | `test_auto_commit_labs.py` |
| D3 | A failed care-team observation was silent | Logs `care_team_observe_failed` with the account and error class, with no patient id or message | `test_closure_privacy_logging.py` |
| D4 | The observation review query had no tenant filter (it relied on RLS only) | `in_this_hospital(CareTeamObservation)` | Existing care-team tests |
| AZ-18 | Approving with edited content could cite another patient's event, and the error revealed whether an event id exists | Citations are checked against the draft's patient by `require_own_events`; the audit records what was signed | `test_az18_event_references.py` |
| AZ-06 | `GET /api/dashboard` and `GET /api/demo/status` with `X-Patient-Id` left no read trail | Both use the patient gate | `test_az05_az06_read_trail.py`, `test_route_authorization.py` (the guard is tightened) |
| L1 | Signing in over a live session left the old session row valid | `start_session` and the MFA-pending path end the old session first | `test_phase2_auth.py` |
| L2 | Passkey challenges had no limit per person and were never purged | At most 20 challenges per person in 5 minutes (far above cancel-and-retry); `purge_ended_sessions` deletes challenges expired over a day ago | `test_phase3_passkeys.py` |

**Documented, not changed:**

- **D5.** Downgrading migrations 0021 and 0018 drops the read-trail and break-glass rows. Take a backup before any downgrade.
- **L3.** During TOTP setup the new seed sits in the signed (not encrypted) session cookie until it is confirmed. This is defence in depth; the change is larger and is left for a later pass.
