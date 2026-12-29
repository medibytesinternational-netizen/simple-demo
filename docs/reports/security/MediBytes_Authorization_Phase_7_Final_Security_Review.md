# MediBytes – Authorization Roadmap Phase 7: Final Security Review

*Prepared 30 December 2026 for the technical lead, the clinical lead and the hospital. Code basis: branch `feat/audit-improvements` at commit `a8f8139` (Phases 1–4, rebased onto `origin` `f7c53d5`), plus the uncommitted Phase 5 and Phase 6 changes listed in Section 4. Nothing here has been deployed.*

## 1. Verdict

**Not ready for sign-off.** The roadmap's completion rule is "no open High or Medium findings, lead and clinical sign-off recorded". One High finding (AZ-01, need-to-know) stays open by decision, and **production verification has not been done**: no access to the deployed system was available, so no setting on it has been checked.

Every other High and Medium finding is closed in code and covered by tests on SQLite and PostgreSQL 18 (clinical schema, superuser and restricted login).

## 2. Finding status

| ID | Severity | Status | Where it was closed, or why it is open | Tests (in `backend/tests/`) |
|---|---|---|---|---|
| AZ-01 | High | **Open (deferred)** | Care-team access remains log-only (`CARE_TEAM_MODE` off or log; start-up refuses anything else). Enforcing it needs D-AZ-01 (reversing the 15 Dec 2026 "no care-team restriction" decision), D-AZ-02 assignment data, D-AZ-03, D-AZ-04, a log-mode pilot and clinical approval. | `test_phase4_care_team.py` (log mode only) |
| AZ-02 | High | Closed | Phase 4: Senior Doctor and Admin recovery by operator command only (D-AZ-06), audited with reason, operator and server account; browser recovery refused; tenant-filtered directory. | `test_az02_operator_recovery.py`, `test_az02_two_hospitals.py`, `test_reset_code_takeover.py` |
| AZ-03 | Medium | Closed | Phase 4: a rejected draft is final (409), recorded as a refusal. | `test_az03_rejected_draft_final.py` |
| AZ-04 | Medium | Closed | Phase 4: lab values from a non-clinical upload are held unconfirmed until a doctor confirms them (Option B). | `test_az04_lab_unconfirmed.py` |
| AZ-05 | Medium | **Closed, one part open** | Phase 5: every break-glass declaration is listed for the Admin's review with the reads made under it, flagged overdue after 24 h (D-AZ-15), reviewed once and never by its declarer, audited. Each declaration was already alerted. *Open:* an alert on unusual break-glass frequency (no threshold has been agreed). | `test_az05_az06_read_trail.py`, `test_phase4_care_team.py` |
| AZ-06 | Medium | Closed | Phase 5: `patient_reads` (D-AZ-09) records person, patient, route template, minute and break-glass id for every request naming a patient; append-only for the application login; kept on purge; no IP or User-Agent; never blocks a request. | `test_az05_az06_read_trail.py` |
| AZ-07, AZ-08 | Low | Closed | Phase 2, and the remote commit `f7c53d5`: billing is Admin-only on dashboards, notes, timeline and AI context. | `test_authz_phase2.py`, `test_aud07_billing_audit_access.py` |
| AZ-09 | Low | Closed | Phase 4: cancelling a clinical task needs the task manager or a reason (D-AZ-10). | `test_az09_task_cancel.py` |
| AZ-10 | Low | **Open** | Task ownership by user id (roadmap Phase 4 Step 6) not started. | none |
| AZ-11, AZ-12, AZ-14, AZ-17, AZ-18, AZ-21 | Low/Info | Closed | Phase 3. | `test_az11_patient_context.py`, `test_az12_no_patient_selected.py`, `test_phase2_auth.py` and `test_aud05_sqlite_production.py` (AZ-14), `test_az17_directory_reload.py`, `test_az18_event_references.py`, `test_az21_reset_tenant.py` |
| AZ-13 | Low | Closed | Phase 4: draft edit and reject take a row lock. | `test_az03_rejected_draft_final.py`, `test_audit_round2_fixes.py` |
| AZ-15, AZ-19 | Low/Info | Closed | Phase 2 and D-AZ-12. | `test_role_permissions.py`, `test_authz_phase2.py`, `test_phase6_role_route_matrix.py` |
| AZ-16 | Low | Closed | Phase 1: refusals logged as `access_denied`. | `test_authz_policy.py`, `test_route_authorization.py`, `test_phase6_role_route_matrix.py` |
| AZ-20 | Info | Closed | Phase 1 housekeeping; D-AZ-13 decided "no two-person rule for now". | `test_role_access_security.py` |

## 3. Decisions

| Decision | Status |
|---|---|
| D-AZ-05, 06, 07, 08, 10, 11, 12 | Decided and implemented (Phases 2–4). |
| D-AZ-09 | Decided 30 Dec 2026: new read-access table. Retention: none until the hospital sets a policy. |
| D-AZ-13 | Decided 30 Dec 2026: no two-person rule for now. |
| D-AZ-15 | Decided 30 Dec 2026: the Admin reviews break-glass within 24 hours. |
| D-AZ-01, 02, 03, 04 | **Open**: block AZ-01 enforcement. |
| D-AZ-14 | **Open**: password re-entry before clinical sign-off (roadmap Phase 4 Step 7). |

Also still open from earlier phases: hospital approval of the notice wording (production deployment is blocked until it is documented), `MFA_ENCRYPTION_KEY` custody, an out-of-hours operator for Senior and Admin recovery, and the read-trail retention period.

## 4. Changes in this phase (uncommitted, for review)

- **Migration `0021_patient_reads`:** the `patient_reads` table (forced row-level security, tenant policy, minute check) and the `reviewed_by` / `reviewed_at` columns on `break_glass_access`.
- **Grants:** `patient_reads` joins `db_roles.FIXED_TABLES`, so the application login gets SELECT and INSERT only, and production refuses a login that could UPDATE, DELETE or TRUNCATE it.
- **Code:** a new `services/read_trail.py`, written from the patient gate; `GET /api/care-team/review` now includes `break_glass`; a new `POST /api/care-team/break-glass/{id}/review`; the purge keeps the read trail.
- **Tests:**
  - `tests/test_az05_az06_read_trail.py`;
  - `tests/test_phase6_role_route_matrix.py`, generated from the served routes: every role without a route's action gets 403 before the handler, logged with the right rule;
  - both added to the clinical and restricted CI jobs.
- **No frontend change.** The review queue is API-only, as the care-team review already was.

## 5. Test evidence (run locally, Windows, Python 3.11, PostgreSQL 18 in Docker)

| Run | Result |
|---|---|
| Rebased Phases 1–4, SQLite, 50 affected files | 1291 passed, 64 skipped, 0 failed |
| Rebased Phases 1–4, PostgreSQL clinical, 53 files | 1400 passed, 6 skipped, 16 failed. 6 were date-dependent tests split by an overnight sleep and passed on rerun. 10 are in `test_local_demo_login.py` (see Section 6). |
| Rebased Phases 1–4, PostgreSQL restricted, 53 files | 1406 passed, 6 skipped, 10 failed (the same 10) |
| Phase 5, SQLite: new tests, care team, route guard, policy | 222 passed, 1 skipped |
| Phase 5, SQLite: patient gate, purge, audit, RLS and performance files | 273 passed, 46 skipped (PostgreSQL-only), 0 failed |
| Phase 5, PostgreSQL clinical and restricted, 14 files | 401 passed, 3 skipped each, 0 failed |
| Phase 6 matrix + Phase 5, PostgreSQL plain / clinical / restricted | 381 passed, 31 skipped / 411 passed, 1 skipped / 411 passed, 1 skipped |
| Final combined run (demo-login fix, Phase 5 and 6, patient access, headers, event references, RLS, two hospitals, route guard, role permissions), PostgreSQL plain / clinical / restricted | 715 passed, 36 skipped / 749 passed, 2 skipped / 749 passed, 2 skipped; 0 failed. Skips need the clinical schema, are SQLite-only, or apply to the demo default patient only. |
| Frontend `tsc --noEmit` (after the rebase) | clean |

**Not run:** the full suite in any mode, Linux CI (Ubuntu, Python 3.13), browser checks, and anything against production.

## 6. Known issues

- **`test_local_demo_login.py`: 10 cases failed in clinical PostgreSQL mode.** The test's own client sent no `X-Patient-Id`, so the AZ-12 rule answered 400 before the cross-patient 404. Fixed in the test only (approved): it now names the open patient as a browser does. The application is unchanged.
- **`backend/.env.example`** shows development values (`MFA_MODE=off`, `USER_NOTICES=off`) and does not mention `MFA_LOG_UNTIL`. Production refuses to start with those values. The rollout runbook (`docs/operations/mfa-and-notices-rollout.md`) is the reference.

## 7. Production verification: not performed

No access to the deployed system or its environment was available. The repository's deployment files (`railway.json`, `Dockerfile`, `docker-entrypoint.sh`) set no security settings, so the values come from the hosting environment and **none has been verified**.

Before sign-off, someone with access must confirm, using test accounts and no real patient data:
- `MEDIBYTES_ENV=production`;
- the restricted application login is used: not superuser, no BYPASSRLS, no DELETE, and SELECT and INSERT only on `security_rollout` and `patient_reads`;
- `CLINICAL_PG_SCHEMA=1` and migration head `0021_patient_reads`;
- `MFA_MODE`: `log` with a deadline no more than 14 days ahead, or `enforce`, for all four roles;
- a valid `MFA_ENCRYPTION_KEY`;
- `USER_NOTICES=on`, after the wording is approved;
- `CARE_TEAM_MODE`: `off` or `log` as agreed;
- a smoke test per role.

The application itself refuses to start when most of these are wrong. That refusal is tested, but it is not evidence about the deployed system.

## 8. Production smoke-test plan (test accounts only, no real patient data)

Run on the deployed system after the configuration checks in Section 7, with one test account per role, against a test patient created for the purpose.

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

Record each result with date, tester and commit. Remove the test patient and accounts afterwards through the approved procedure.

## 9. Needed for sign-off

1. **AZ-01:** decisions D-AZ-01 to D-AZ-04, assignment data, a log-mode pilot and clinical approval; or a recorded acceptance of the risk by the technical and clinical leads.
2. **AZ-10** (Phase 4 Step 6) and **D-AZ-14** (Phase 4 Step 7), or a recorded deferral.
3. A green Linux CI run on the final commit.
4. Production verification as listed in Section 7.
5. Sign-off by the technical lead, the clinical lead and the hospital.
