# Role-Based Dashboards: Implementation Report

**Spec:** "Clinical Role Dashboards" design report, 15 Dec 2026 (12 pages)
**Branch:** `feat/admin-tabs` (no new branch, no PR). **Nothing is committed.**
**Result:** Senior, Junior and Nurse dashboards, the read-only `GET /api/my-work`, and role sidebars and start pages are built. Final full SQLite suite: **1762 passed, 0 failed, 60 skipped**.

## 1. Decisions D-1 to D-7

You told me to implement the PDF and use its recommended decisions where they fit the approved project decisions. I treated that as approval of the recommendations, since none conflicts with a standing decision.

| # | Decision | Done |
| --- | --- | --- |
| D-1 | Add read-only `GET /api/my-work` | Yes |
| D-2 | Start page for Senior, Junior and Nurse is Dashboard | Yes (`roles.ts`; the server's `home` hint matches) |
| D-3 | Remove Alert Quality from the Senior dashboard | Yes (Admin keeps it under MediBytes Performance, unchanged) |
| D-4 | Show the Progress page to the Nurse | Yes (its API is already open to all roles) |
| D-5 | Nurse Discharge and Lab results stay view-only | Yes (no change to those pages) |
| D-6 | Titles "My Work" and "My Shift"; sidebar label stays "Dashboard" | Yes |
| D-7 | Nurse tile "Doses recorded today" | Yes, from real administration records |

## 2. What each role gets

**Admin:** unchanged. Same sections as before (Right now, Pending work, Ward occupancy). `/my-work` answers the Admin 403 and the Admin page never calls it.

**Senior doctor** (existing dashboard, reorganised in the PDF's order):
- **Waiting for my sign-off:** four tiles (MediBytes Analysis to approve, Discharges to sign, Critical alerts to acknowledge, Reports to confirm). A tile filters the Patients table and shows a "Show all patients ✕" chip.
- **Needs attention:** unchanged.
- **Task queue · all patients:** every open task, in queue order, with Open in Tasks (accept, assign and escalate stay on the Tasks page).
- **Other queues:** Referrals, Investigations, Medicine differences. **Ward occupancy** now also shows free beds.
- **Patients:** as before, plus the filter.
- Alert Quality is removed.

**Junior doctor, "My Work" (new):** Right now (4 tiles), My tasks, Prepare for the senior doctor (draft notes, labs to review, OCR reports, discharge summaries with who signs), Patients in care. No Senior-only action is shown; critical alerts are counted as "wait for the senior doctor".

**Nurse, "My Shift" (new):** Right now (My nursing tasks, Alerts I can acknowledge, Patients in care, Doses recorded today), My nursing tasks, Alerts to check (a critical row says "Senior doctor acknowledges" and has no button), Patients by ward with Open patient, Record a dose (Medicine check) and Record a reading (ICU flow sheet).

## 3. Backend: `GET /api/my-work`

- Route in `routes/hospital.py` (the hospital-level module, so no open-patient check); logic in the new `services/my_work.py`.
- **Permission:** `work_task` (Senior, Junior, Nurse). No new permission. Unauthenticated: 401. Admin: 403.
- **Read-only:** no writes, escalations or commits. A test compares audit rows and task state before and after.
- **Parts** (a part is absent, not empty, when the role lacks its permission):

| Part | Included when | Rule |
| --- | --- | --- |
| `tasks` | always | open tasks, `visible_to_actor` (Senior all, others own role), queue order |
| `alerts` | always | open alerts with `can_acknowledge` (critical only for a Senior) |
| `drafts` | `edit_draft` | pending clinical drafts (not F9 discharge, not billing F12/F13) |
| `labs` | `review_lab` | unreviewed latest lab results of active stays, with their flag |
| `reports` | `confirm_document` | OCR reports needing confirmation |
| `discharges` | `discharge_draft` | active stay whose required documentation is complete (the existing discharge-readiness list) and no discharge draft yet |
| `doses_today` | `give_medicine` | count of administration events recorded today, all patients |

- **Today** is the hospital's calendar day (Asia/Kolkata wall time, midnight to midnight).
- **Patients:** only registered patients are returned, each row with name, MRN, ward and bed.
- **Cost:** one set of hospital-wide reads (the existing `prefetched` mechanism); a test shows the query count does not grow when patients are added.

## 4. Sidebar and start pages (`components/roles.ts`)

| Role | Start page | Sidebar change |
| --- | --- | --- |
| Admin | `/dashboard` | none |
| Senior | `/dashboard` (was `/tasks`) | none (Dashboard already there) |
| Junior | `/dashboard` (was `/tasks`) | + Dashboard |
| Nurse | `/dashboard` (was `/tasks`) | + Dashboard, + Progress |

No page was removed. The server's `home` hint in `identity.py` now says `/dashboard` for all roles (the UI reads `roles.ts`; the hint was only informational). No permission changed.

## 5. Files

**Created:** `backend/app/services/my_work.py`, `backend/tests/test_my_work.py`, `backend/tests/test_role_dashboard_navigation.py`, `frontend/src/features/roleDashboards/` (`types.ts`, `parts.tsx`, `JuniorMyWork.tsx`, `NurseMyShift.tsx`).
**Modified:** `backend/app/routes/hospital.py` (route + import), `backend/app/services/identity.py` (home hint only), `frontend/src/pages/Dashboard.tsx`, `frontend/src/components/roles.ts`.
`Dashboard.tsx` now imports `patientStatus` and `place` from the new shared file instead of defining them (same behaviour). The `useCan` and role check now treats a known Admin role as Admin at once, which removes a brief flash of Senior sections before the permissions load.

## 6. Tests

| Check | Result |
| --- | --- |
| `test_my_work.py` | 16 passed: 401, Admin 403, tasks per role across two patients, patient/ward/bed on rows, unregistered patient never listed, critical-alert flag per role, role-specific parts (a Nurse never gets drafts, labs, reports or discharges), pending drafts only, reviewed labs drop out, doses counted by hospital day (23:55 and midnight edges), read-only, empty state, query count |
| `test_role_dashboard_navigation.py` | 4 passed: Admin navigation unchanged, start pages, sidebars (19, 18, 14 pages incl. Dashboard), server hint |
| Full SQLite suite | **1762 passed, 0 failed, 60 skipped** (skips need PostgreSQL or S3) |
| `tsc --noEmit` and production build | pass (build written to a scratch folder, not `frontend/dist`) |

The endpoint tests were written after the code, not before, so they were not seen failing first.

## 7. Browser verification

Done in headless Chrome against my own backend (development mode, a temporary SQLite database, real password sign-in for the four test users, ports 8791 and 5791; both stopped afterwards). Screenshots: `PR descriptions/role-dashboard-screenshots/` (`admin`, `senior`, `junior`, `nurse`).

- Each role lands on `/dashboard` and sees its own page; the sections and sidebar match the PDF.
- No failed API calls and no console errors for any role, apart from the normal 401 on the "who is signed in?" check before login.
- Senior: a tile filters the Patients table, the chip clears it, an empty filter says "No patients have this item.", Open in Tasks opens `/tasks`.
- Junior: Open lab results goes to `/notes?tab=labs`, Open discharge to `/discharge`.
- Nurse: Record a dose goes to `/safety?tab=meds`, Record a reading to `/notes?tab=icu`, Open in Clinical alerts to `/safety?tab=alerts`; Progress appears in the sidebar and opens.
- One real defect was found this way and fixed: the Admin page briefly called `/my-work` and got 403 before its permissions loaded.

## 8. Differences from the PDF and limits

- **"Oldest 1 day" and "3 warnings" notes** on the Senior tiles are not shown (the dashboard data has no draft age); the tiles show the patient count and who may act instead.
- **Task queue** lists every open task in queue order. The PDF's "due soon" has no stated threshold, so none was invented.
- **"Discharges without a draft"** is read as: active stay, required documentation complete (the existing discharge-readiness rule), no discharge draft yet. Please confirm this is what the clinical lead means.
- **Doses recorded today** counts all patients (no nurse-to-ward or nurse-to-patient link exists), by the time the dose was recorded.
- **Discharges to sign** uses the existing summary count, which also includes a draft marked "model unavailable"; the filter uses ready drafts only, so the two can differ by that case.
- **Netlify preview** (`VITE_DEMO_MODE`): `/my-work` has no mock data, so the Junior and Nurse pages show error banners, and the Senior task queue shows one too (an earlier version of this report said the Senior page works; that was wrong). See section 11.
- **Seed data** has one patient, so multi-patient layouts (several wards) were checked in tests and not on screen.
- Admin was compared by sections and request logs, not pixel for pixel.
- Discharge interpretation: **clinical confirmation pending** (section 10).

## 9. Unchanged

Database schema, migrations and seed data; every role permission and authentication check; clinical workflows; the Admin dashboard and tabs; AUD-01 to AUD-24 (their tests are in the 1762). No commit, push, branch or PR was made, and nothing was removed other than Alert Quality from the Senior dashboard, as specified.

## 10. Discharge interpretation: clinical confirmation pending

"Discharges without a draft" is implemented as: an active stay, required documentation complete (the existing discharge-readiness rule, `REQUIRED` in `f09_discharge.py`), and no discharge draft yet. It reuses an existing rule and invents none, but nobody clinical has confirmed this is what the design meant. Left unchanged, as instructed. **Pending: clinical lead.**

## 11. Netlify preview: findings and recommendation (nothing changed yet)

**Cause (checked in a preview build in headless Chrome, role chosen through the preview's own menu):** a missing preview mock, not an application or API problem. The preview never contacts a server; `demo/mockApi.ts` answers only from `fixtures.json` (captured as the Admin, 37 entries, no `/my-work`) and throws a 404 "not available in the current patient records" for anything else. The pages show that as an error banner. Result per role in the preview: Junior and Nurse show three banners each; the Senior shows one (task queue); the Admin shows one banner for its insights section, which has no fixture either and was already like that before this work. Authentication is not involved and nothing was weakened.

**Options:**
1. **Honest notice in the preview (recommended, smallest):** when the build is the preview, the My Work, My Shift and Senior task-queue lists show one plain line, "This list needs the live backend and is not part of the offline preview", instead of an error banner. About 10 lines in `features/roleDashboards/parts.tsx` and `Dashboard.tsx`. No fixture and no invented data.
2. Derive `/my-work` in `demo/contract.ts` from the existing `/tasks`, `/alerts`, `/documents` and `/investigations` fixtures, as that file already does for other responses. Richer, but about 60 lines that copy backend rules into TypeScript, can drift, and cannot show role differences because the fixtures were captured as the Admin.
3. Capture one `/my-work` fixture per role from the live demo backend. Realistic, but the fixtures file is tied to the Admin's capture and the preview has no per-role data today.

**Option 1 was chosen and implemented. See section 15.**

## 12. PostgreSQL 18 verification

Environment: Docker container `medibytes-pg18-test` (postgres:18.7, `127.0.0.1:55432`; Docker Desktop was started for this and is left running). Port 5432 and the user's PostgreSQL service were not touched. Three fresh databases were used.

| Run | Login and schema | Tests | Result |
| --- | --- | --- | --- |
| 1. Plain | superuser, non-clinical schema | `my_work`, navigation, dashboards, tasks, all AUD, role permissions, phases 1 to 5, patient scope (1126 selected) | **1085 passed, 1 failed, 40 skipped** |
| 2. Clinical | superuser, clinical schema (`TEST_CLINICAL_SCHEMA=1`) | **full suite** | **1806 passed, 7 failed, 9 skipped** |
| 3. Restricted | `mb_dash_app` (demo login: no superuser, no BYPASSRLS, no CREATEROLE, owns no tables; migrations as the owner), clinical schema | same selection as run 1 (1126) | **1119 passed, 2 failed, 5 skipped** |

The suite is run as the demo login (with DELETE) because it resets the demo data. The no-DELETE production login and cross-hospital isolation are proven by `test_phase4_rls.py`, which ran (not skipped) in run 3 and passed.

**Failures, all explained:**
- **2 were my own tests**, fixed (test code only, no application code): `test_a_task_of_a_patient_who_is_not_registered_is_never_listed` (the clinical schema's foreign key already forbids a task of an unregistered patient, so it is skipped there) and AUD-11's `test_the_prefetch_path_gives_the_same_answer` (events with identical times have no defined order in SQL; it now compares the times in order and the ids as a set). After the fix: `test_my_work.py` and `test_aud11_event_window.py` pass in all three configurations (24 on plain, 23 plus 1 skip on clinical, 55 passed plus 1 skip together with the RLS tests on the restricted login) and 24 on SQLite.
- **5 were already failing before this work**, and fail the same way on the committed `HEAD` code (checked in a scratch copy of `HEAD` on its own database): `test_f09_discharge.py` (2), `test_f13_leakage.py` (2), `test_f16_timeline.py` (1). Their test data breaks constraints that only the clinical PostgreSQL schema has (a "draft" event status, a "Daycare" or "inpatient" encounter kind, a write-once update). Not caused by the dashboards or the audit fixes, and not touched. They should be fixed separately.

I did not re-run the whole PostgreSQL suite after the two test-only fixes; the affected files were re-run as stated.

**No genuine PostgreSQL compatibility bug in the dashboard or audit code was found, so no application code was changed.**

## 13. Role access and security, confirmed on PostgreSQL

Confirmed by `test_my_work.py` passing on plain, clinical and restricted logins:
- No sign-in: 401. Admin: 403 (the endpoint is not for the Admin).
- Senior sees every open task; Junior and Nurse see only tasks given to their own role. A task of another role never appears.
- A critical alert is not acknowledgeable by Junior or Nurse (`can_acknowledge` false); a warning is acknowledgeable by all three.
- Drafts, labs, reports and discharges appear only for Senior and Junior; a Nurse never receives them. `doses_today` appears only for a Nurse.
- The endpoint is read-only: audit rows and task state are identical before and after several reads, as every role.
- The number of queries does not grow with the number of patients.

Existing protections, run on all three configurations: all 24 AUD test files, role permissions, single-doctor, phases 1 to 5 (authentication, patient access, row-level security, audit chain) and patient scope. The only failures anywhere are the 7 above.

## 14. Remaining limitations

- Netlify preview: the lists that have no preview data show a notice instead of data (section 15). The preview still cannot show real task, alert or lab lists, by design.
- Discharge interpretation needs clinical confirmation (section 10).
- 5 older tests fail on the clinical PostgreSQL schema at `HEAD` already (section 12).
- The test suite cannot run on the no-DELETE production login (it resets the demo data); production-login behaviour is covered by the row-level-security tests.
- Nothing is committed; the browser check used one patient.

## 15. Netlify preview notice (Option 1 implemented)

**What changed.** In a preview build, a dashboard list that has no captured data now shows one plain information line instead of a red error banner:

"This dashboard requires the live MediBytes backend. Some dashboard information is unavailable in the preview."

**How the preview is detected.** The existing `DEMO_MODE` constant (`frontend/src/demo/config.ts`, set only when the build has `VITE_DEMO_MODE=true`). The notice shows only when `DEMO_MODE` is true **and** the failed read was the preview's own 404 ("not available in the current patient records"). Any other failure, and every failure in a real build, still shows the red error banner with "Try again".

**Files changed** (frontend only, nothing in the backend):
- `frontend/src/features/roleDashboards/parts.tsx`: new `isPreviewGap` and `PreviewNotice`; the shared `Rows` list shows the notice (covers the Junior and Nurse lists).
- `frontend/src/pages/Dashboard.tsx`: the Senior's "Task queue · all patients" box shows the same notice.
- `backend/tests/test_preview_notice.py` (new, 3 source-level tests).

No mock patient data, fixtures, API behaviour, authentication, permission or dashboard logic was touched. The preview still makes no network requests.

**Test results (real runs):**
- Preview build in headless Chrome, each role chosen with the preview's own menu: Junior shows the notice 3 times and no error banner; Nurse the same; Senior shows it once (task queue); no `/my-work` request is made. The Admin page still shows its own "Could not load this section" banner (the insights overview has no preview data; this was already so and is not part of this change).
- Real build: `isPreviewGap` is compiled down to the constant `false` (`DEMO_MODE` is fixed at build time), so the notice cannot appear. The real-backend browser run from section 7 was not repeated, because none of its code path changed; the 3 source tests above pin the real error banner.
- `tsc --noEmit`: no errors. `vite build` passes for the real build and for the preview build (`VITE_DEMO_MODE=true`).
- Tests: `test_preview_notice.py`, `test_aud24_frontend_items.py`, `test_role_dashboard_navigation.py` and `test_my_work.py` together: **25 passed**. The full suites were not re-run, since only two frontend files changed.

**Known detail.** The Junior and Nurse pages repeat the same notice once per list (3 times). It is accurate but repetitive; collapsing it to one line would mean changing the page layout, which was not asked for.

## 16. Final environment status (2026-12-17)

**Cleaned up (only what this verification started):**
- Container `medibytes-pg18-test` (port 55432): stopped, status "Exited (0)". It is stopped, not deleted, so it can be started again.
- Docker Desktop: quit (it was started for this work). No containers are running and no Docker Desktop process remains.
- My temporary servers (backend on 8791, preview servers on 5791 and 5792): stopped earlier; nothing is listening on those ports.
- The disposable test databases (`mb_dash_*`) stay inside the stopped container's data and are not part of the repository.
- The existing PostgreSQL service `postgresql-x64-18` was not stopped, restarted or modified; it is still "Running". Port 5432 was never connected to.

**Git state (checked, nothing changed):**
- Branch `feat/admin-tabs`, HEAD `caf1144`. No new commit, nothing staged, no unpushed commit, no PR opened by me, no branch switched.
- Working tree: 71 modified files and 37 untracked files/folders (the AUD-01 to AUD-24 helpers and tests, the dashboards' backend service, tests and `frontend/src/features/roleDashboards/`). All are still present.
- Backup tag `backup/pre-rewrite-cdb2b12` is still there.

**Outstanding items (not done, need a decision or a person):**
1. Clinical confirmation of the "discharges without a draft" reading (section 10).
2. 5 older tests that fail on the clinical PostgreSQL schema at `HEAD` already (section 12); a separate fix.
3. The full PostgreSQL suite was not re-run after the two test-only fixes and the preview change; only the affected files were.
4. Earlier open decisions: AUD-07's four unlocked routes, AUD-09's three items, AUD-17's two read routes, the Railway variables `DEMO_SQLITE_OK` and `OUTSIDE_AI_APPROVED`, and `npm ci` in `frontend/`.
5. Commit and PR #16 update: waiting for your instruction.
