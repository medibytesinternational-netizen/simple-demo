# MediBytes — AZ-01 Care-Team Enforcement: Design and Decision Request

**Status:** design only. Enforcement is **not built and not enabled**. It is blocked on decisions D-AZ-01 to D-AZ-04 and on an authoritative assignment source (Section 6).
**Code basis:** branch `feat/audit-improvements`, HEAD `3347151` plus the uncommitted changes from the 30 Dec 2026 pass.
**Date:** 30 December 2026.
**Audience:** the technical lead, the clinical lead and the hospital administrator.

## 1. The finding

AZ-01 (High): any Senior Doctor, Junior Doctor or Nurse can open any registered patient in the hospital. Nothing in the system limits them to the patients they are caring for.

What limits access today:

- **Tenant isolation:** another hospital's patients return 404 (PostgreSQL row-level security plus the application's filters).
- **The patient gate:** an unregistered patient returns 403.
- **Role permissions:** each action has an explicit permission.
- **The read trail (AZ-06):** every opening of a patient record is recorded.
- **Break-glass review (AZ-05):** each break-glass declaration is reviewed by the Admin within 24 hours.

AZ-01 stays **Open**. On 15 December 2026 the decision was "no care-team restriction", and on 30 December 2026 AZ-01 was deferred. Both decisions were communicated by the user; neither is signed. Calling AZ-01 complete would require either enforcement or a **signed** acceptance of the risk.

## 2. What already exists (built, tested, log-only)

| Part | Where | State |
|---|---|---|
| Assignments: patient, encounter and ward scopes; primary and cross-cover kinds; start, end and revoke times | `care_team_assignments` table (migration 0018), `services/care_team.py` (`assign`, `revoke`, `access_reason`) | Built |
| Operator command to assign and revoke | `python -m app.care_team assign\|revoke` | Built |
| Log mode: every patient request by a role in `CARE_TEAM_ROLES` is checked. A would-be denial is stored as one row per person and patient, with a count, and the first one writes a `care_team_would_deny` security event naming the account only | `care_team.observe`, called from the patient gate `identity.require_browsable_patient` | Built; `CARE_TEAM_MODE=off` by default, `log` allowed |
| Admin review of would-be denials and break-glass declarations | `GET /api/care-team/review` (`review_care_team`) | Built |
| Break-glass with a reason, expiry, Admin review within 24 h, and an optional frequency alert (3 in 24 h, log only, off) | `care_team.break_glass`, migrations 0018, 0021 and 0022 | Built |
| Start-up guard: `CARE_TEAM_MODE` must be `off` or `log`; anything else stops start-up | `config.startup_problems` | Built |

No enforcing code path exists. It was deliberately not written, so that it cannot be switched on by a configuration mistake.

## 3. Recommended authoritative assignment source

**Recommendation:** the hospital's admission, discharge and transfer system (ADT/HIS) as the single source for:

- **ward assignments:** which wards each nurse, junior and senior covers, taken from the rota or roster system;
- **encounter assignments:** the consultant of record and the admitting team, taken from the ADT encounter.

Manual assignments in MediBytes should be used only for cross-cover and exceptions. Each one should be time-limited and record who granted it, as `assign(..., kind="cross_cover", hours=...)` already does.

Why this source:

- A clinical team's patient list changes every shift.
- Hand-entered assignments go stale within hours, and then they either block care or are bypassed.

**Not known (decision D-AZ-02):**

- which system the hospital uses;
- whether it can export rota and encounter assignments;
- in what format (HL7 v2 ADT A01/A02/A03/A08, FHIR `EncounterParticipant` / `CareTeam`, or a CSV roster);
- how often, and who owns the data.

**No assignment data has been invented.** The demo and test databases contain only synthetic assignments made by the tests.

## 4. Schema and migrations (proposed; none needed for the pilot)

The existing `care_team_assignments` table already covers patient, encounter and ward scopes. If an ADT/roster feed is approved:

| Migration (proposed) | Change | Why |
|---|---|---|
| `0024_care_team_source` | Add `source varchar(32) NOT NULL DEFAULT 'manual'` (manual, adt or roster) and `source_ref varchar(128)` (the feed's own message id) to `care_team_assignments`; add a unique index on (`tenant_id`, `source`, `source_ref`) | Idempotent feed loading; a manual entry can be told apart from a fed one |
| `0025_care_team_feed_runs` | A table recording each feed load: start, end, rows added, ended and rejected, and an error class | The Admin can see that the feed is current. Enforcement can then fail closed when the feed is stale (Section 5) |

Both migrations would only add columns, a table and an index, each with a downgrade. The restricted application login would get INSERT and UPDATE only, matching the current table grants. **They are not written now**, because the feed format is unknown (D-AZ-02).

## 5. API and frontend enforcement plan (to build only after Section 6 is signed)

**API: one place to decide.** `identity.require_browsable_patient` already calls `care_team.observe`. Enforcement would add `CARE_TEAM_MODE=enforce`, which:

1. calls `care_team.access_reason(db, user, patient)`;
2. when the reason is `None`, refuses with the answer chosen in D-AZ-03:
   - **404**, consistent with how other patients' records are hidden (Phase 3 decision), or
   - **403 with a "break-glass available" marker**, so the frontend can offer break-glass;
3. writes an `access_denied` audit entry and a security event (account only), and never logs the patient id.

**Fail-closed rules:**

- No assignment and no break-glass: refuse.
- Feed stale beyond an agreed age: refuse with a clear reason, or fall back to break-glass only. Which one is a clinical decision.
- An error while checking: refuse.

The start-up guard would accept `enforce` only when a feed run newer than the agreed age exists.

**Lists and search:** these surfaces must be filtered too, or enforcement leaks patient names:

| Surface | Current behaviour | Under enforcement |
|---|---|---|
| `GET /api/patients` (`platform.py`) | All registered patients | Only patients with an active assignment for the person, or a live break-glass |
| `GET /api/hospital/patients`, `GET /api/hospital/dashboard`, `GET /api/dashboard` | Hospital-wide | Clinical roles see their own patients only; the Admin follows D-AZ-04 |
| `GET /api/recent-patients` | The person's recent list | Drop patients no longer assigned |
| `GET /api/alerts`, `GET /api/tasks` | Hospital or team wide | Filter by assignment; tasks assigned to the person by `assigned_user_id` stay visible |
| Patient search (frontend `Patients` page) | Searches the full list | Only the filtered list, plus "not on your list: declare break-glass" |

**Frontend:**

- The 403 or 404 response shows "This patient is not on your care-team list", with a break-glass button (reason required, 10–500 characters) for the roles D-AZ-03 allows.
- The patient list shows "My patients".
- The demo mock API (`demo/mockApi.ts`) mirrors the server.

**Rollout:**

1. `log` pilot on real assignment data.
2. The clinical lead reviews `GET /api/care-team/review`, the would-be denials, for an agreed period.
3. Fix assignment gaps.
4. Switch to `enforce` one ward at a time.

## 6. Decisions needed (exact wording for sign-off)

| ID | Question | Owner | Options |
|---|---|---|---|
| D-AZ-01 | Should Senior Doctors, Junior Doctors and Nurses be limited to patients on their care team? This reverses the 15 Dec 2026 "no care-team restriction" decision. | Clinical lead | (a) Yes, enforce after a pilot; (b) No: sign a written acceptance of the AZ-01 risk with a review date |
| D-AZ-02 | What is the authoritative source of care-team assignments, who owns it, and how is it delivered (HL7 ADT, FHIR, CSV roster) and how often? | Hospital administrator / IT | Name the system, owner, format and frequency |
| D-AZ-03 | What happens outside the care team: refuse with 404, refuse with 403 plus break-glass, or allow with a recorded reason? Which roles may declare break-glass? | Clinical lead | 404 / 403 + break-glass / allow-and-record |
| D-AZ-04 | Which patients may the Admin (`doctor` role) open: all, or only patients on their own care team plus review screens? | Clinical lead + hospital administrator | All (current) / own care team + review |
| D-AZ-01a | Length of the log-mode pilot and the acceptable would-be-denial rate before enforcing | Clinical lead + technical lead | e.g. 2 weeks, fewer than 1 % of reads |
| D-AZ-01b | Behaviour when the feed is stale (age limit; refuse or break-glass only) | Clinical lead + technical lead | Age in hours; refuse / break-glass only |

## 7. Four-role test matrix (to be written with enforcement)

Legend:

- **A:** allowed.
- **R:** refused with the D-AZ-03 answer, an `access_denied` audit entry and a security event.
- **BG:** allowed only after break-glass.
- **L:** logged as a would-be denial and allowed (log mode).

| Case | Admin (`doctor`) | Senior | Junior | Nurse |
|---|---|---|---|---|
| Patient assignment, active | A | A | A | A |
| Encounter assignment on the patient's encounter | A | A | A | A |
| Ward assignment, patient has an active stay on that ward | A | A | A | A |
| Ward assignment, patient discharged | per D-AZ-04 | R | R | R |
| Assignment ended or revoked | per D-AZ-04 | R | R | R |
| Assignment not yet started | per D-AZ-04 | R | R | R |
| No assignment, live break-glass | A | A | A | A (if D-AZ-03 allows nurses) |
| No assignment, break-glass expired | per D-AZ-04 | R / BG | R / BG | R / BG |
| No assignment, log mode | A (not checked) | L | L | L |
| Other hospital's patient | 404 | 404 | 404 | 404 (unchanged, tenant isolation) |
| Unregistered patient | 403 | 403 | 403 | 403 (unchanged) |
| `GET /api/patients` lists only own patients | per D-AZ-04 | yes | yes | yes |
| Dashboards, alerts, tasks, recent patients filtered | per D-AZ-04 | yes | yes | yes |
| Feed stale beyond the agreed age | per D-AZ-01b | per D-AZ-01b | per D-AZ-01b | per D-AZ-01b |
| Check raises an error | R | R | R | R (fail closed) |

The log-mode rows are already covered by `tests/test_phase4_care_team.py` and `tests/test_az05_az06_read_trail.py`. The enforcement rows have no tests yet, because there is no enforcing code.

## 8. What was done in this pass, and what is blocked

**Done:** this design; confirmation that the existing log-mode infrastructure, Admin review, break-glass and operator command are complete and covered by the passing test suites.

**Not done, by rule:**

- no `CARE_TEAM_MODE=enforce`;
- no list filtering;
- no invented assignments;
- no feed migrations, because the format is unknown.

**Blocked on:** D-AZ-01, D-AZ-02, D-AZ-03 and D-AZ-04 (signed), real assignment data, and a log-mode pilot.
