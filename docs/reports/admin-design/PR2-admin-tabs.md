> **Built on `feat/role-permissions` (#15). Merge #15 first, then this PR straight after (or both together): #15 removes the Admin audio intake and this PR restores it, so #15 must not go live on its own.**

## Admin tabs: Dashboard health, Hospital Activity, Doctors & Staff, MediBytes Performance, Credits & Usage

This PR is for the Admin only (new permission `view_insights`). Every figure is counted from records that already exist: no new tables, no migrations, no seed changes. Every number opens the records behind it, and the drawers are read-only.

### The 9 Admin sidebar tabs

| Group | Tab | What it does |
|---|---|---|
| Overview | **Dashboard** | Shows the Right now band with workflow health (Features 1 and 3), plus Pending work and Ward occupancy. The header has Patient list, **Credits**, Refresh and "Data as of …". No Needs attention and no Revenue at risk tile for the Admin (see the review fixes below). |
| Overview | **Hospital Activity** | Has period, ward and visit-type filters, the period cards (Feature 1), and the Performance comparison chart and table plus the Ward comparison (Feature 2). Also shows bed occupancy. |
| People | **Patients** | The existing patient list, plus an Admin-only filter by doctor or nurse. Names open the patient's profile (Notes and Charts tabs); each row has a **Billing** button. |
| People | **Doctors & Staff** | No period filter. Names and View profile open each person's profile: current patients (from tasks and notes), open tasks, notes waiting for their approval, and notes signed in the last 7 days. |
| People | **New Patient** | Registration, with the consultation recording restored (see below). |
| MediBytes | **MediBytes Performance** | Shows notes approved unchanged, edited or rejected; report values confirmed, typed or corrected; and safety totals (allergy conflicts, alerts raised, dismissed, false positive) without rule names. These are approval and correction rates, not "accuracy". |
| MediBytes | **Credits & Usage** | Shows the balance, buying a pack, use by operation, daily use and history. |
| Operations | **Billing** | Without a patient: a hospital overview (Revenue and claims chart, Revenue at risk). With `?patient=`: that patient's claim review and revenue leakage, labelled "Demo bill data". |
| Admin | **Audit Logs** | Existing. |

### Admin audio intake restored (commit 7426c1c)

#15 removed recording at registration. This PR puts it back on the New patient page:
- the consent checkbox, Record audio and Upload voice, the OPD report preview, and Save to record;
- `POST /intake/audio`, plus the intake audio status and attach steps.

The rules:
- `POST /intake/audio` needs `register_patient` (Admin only) and refuses a recording without the patient's consent. Senior, Junior and Nurse get 403.
- **No permission changed.** After saving, the OPD draft is signed only if the person saving holds `approve_draft`, and reviewed documents are committed only with `confirm_document`. The Admin holds neither, so the OPD report waits in Drafts for a senior doctor and "Print OPD report" appears once it is signed. Whether the Admin may sign is still open.
- Doctors and nurses keep their own recording: OPD consultation, Ward round and Progress notes.

Full transcription was not tested end to end, because that needs the MediBytes transcription service.

### Team-lead review fixes (commit b78881f)

1. **Doctors & Staff:** Today / 7 days / 30 days removed; Refresh and "Data as of" stay. Names and View profile open the profile. "Notes signed" is labelled "(last 7 days)".
2. **Patients:** names open a profile (a details view, not a dashboard). New tabs:
   - **Notes:** signed notes, with date and summary.
   - **Charts:** latest vitals, lab results with flags, current medicines.

   Profile data is always requested for that patient's own id, so two patients never mix.
3. **Billing button** on every patient row opens `/revenue?tab=claim&patient=<id>`. The page heading names the patient.
4. **Billing has no fallback patient for the Admin.**
   - Before, Billing opened without a patient showed Ravi Menon's bill.
   - Now it shows a hospital overview and "No patient selected", with no patient bar.
   - Every billing request names its patient, and the open patient follows the address.
5. **Credits & Usage:** "Credits per operation" removed. The rest is unchanged.
6. **MediBytes Performance, Safety:** the rule table, rule names and "Alert quality by rule" are removed from this page, including the Rule column in the alert lists behind each number. The safety checks themselves are unchanged.
7. **Revenue and claims** (Billing overview), for the chosen period (Today / 7 days / 30 days):
   - **Review packs prepared** per day, as a chart. These come from the existing `claim_reviews` table. The app sends no claims to insurers, so these are review packs, not submitted claims.
   - **Revenue lost to claim deductions** shows **No data**. No table records insurer settlements or deductions; approved to stay that way, with no database change.
8. **Dashboard:**
   - **Revenue at risk moved to Billing (approved).** It adds up every stay that has a bill, and with demo data only Ravi Menon has one, so on the dashboard it was one patient's bill.
   - **Needs attention removed for the Admin only (approved).** The Senior doctor keeps it.
   - **Credits** link added in the header.
9. **Display fix:** every drawer title was navy on the navy header, so patient and staff names could not be read. Profile tables now scroll inside their own box on phones.

**New route:** `GET /api/insights/claims?period=` (read-only, `view_insights`, Admin only). No schema change, no migration, no permission change.

### Features 1–3 from the design report, split into separate tabs

- **Feature 1, Hospital Overview.**
  - The Dashboard's Right now band has 6 tiles (Revenue at risk now sits on the Billing overview):
    - Patients in care: a tall tile listing every ward, empty wards included.
    - Critical alerts: "N alerts open · oldest …".
    - Overdue tasks: "N escalated".
    - MediBytes Analysis to review: "oldest …".
    - Discharge blockers: "N of M stays with a summary started".
    - Revenue at risk (on Billing): findings and stays, labelled "Demo bill data".
    - HMIS link: Connected / Not connected / Sync failed, with last sync and failed count.
  - Each tile opens a drawer with the report's columns, a ward filter, Load more, and Open patient plus the right page link.
  - Hospital Activity has the period cards.
- **Feature 2, Performance Comparison** (Hospital Activity tab).
  - The metric table lets ↑ ↓ keys select a row.
  - The chart shows this period (solid line) against the previous one (dashed). Its heading reads like "Discharges per day · 16 vs 17 · ▼ 1 (−6%)", and the legend shows both date ranges.
  - Hovering a day shows a box like "Mon 8 Dec: 4 discharges · Mon 1 Dec (previous): 2 · Click to see the 4 records". Days with 0 can't be clicked.
  - The day drawer has ‹ › buttons for the next and previous dates, and Back to chart.
  - Today is drawn as paired bars. Show data table swaps the chart for a table.
  - The ward table has Admissions, Discharges, Critical alerts raised, Tasks on time % and "Filter ›", which adds a ward chip to the toolbar.
- **Feature 3, Hospital workflow health** (Dashboard tab).
  - The headline reads like "1 of 5 measured indicators green · 1 amber · 2 red · 1 target not set".
  - "What is this?" opens a table: indicator, what is counted, Green / Amber / Red limits, and the current status.
  - Each status is shown as colour + shape + word: ● GREEN, ▲ AMBER, ■ RED, ○ TARGET NOT SET (dashed grey), and "—" NO DATA with the reason.
  - New endpoint: `GET /api/insights/health`.
- **Not built:** the Feature 4 AI assistant (no button, drawer or `POST /api/insights/ask`), and no HMIS Link tab.

### Green / Amber / Red limits are PROVISIONAL: management must approve them (Decision D-9)

The product owner chose these as starting values. The app shows "Targets: provisional - awaiting management approval" beside the headline and in "What is this?". All limits are in one place: `THRESHOLDS` / `HMIS_TARGET` in `backend/app/services/insights.py`.

| Indicator | Green | Amber | Red |
|---|---|---|---|
| Critical alerts open | 0 | 1–2 | 3 or more |
| Overdue tasks | 0 | 1–3 | 4 or more |
| MediBytes Analysis to review | 0–2 | 3–5 | 6 or more |
| Discharge blockers | 0 | 1 | 2 or more |
| Revenue at risk | Target not set | | |
| HMIS link | Connected, nothing failed | Messages waiting or held | Last sync failed, or a message failed |

If no hospital system is connected, the HMIS link shows "No data" with the reason and isn't counted in the headline.

### Other display choices

- **All time** is a period option on Hospital Activity and MediBytes Performance. It starts at the first record and has no previous period, so the cards and table say "No comparison for All time" and the dashed line and Previous column are hidden. Other tabs don't offer it, and the API refuses `period=all` for them.
- **Measured / Derived labels.** Measured means a direct count of records. Derived means it's calculated from two or more fields: in care now, on-time rate, median resolution time, discharge blockers, revenue at risk.
- **Arrow colours** follow which direction is better for each metric:
  - green when going up is better: discharges, notes signed, discharge summaries, alerts resolved, tasks completed, on-time rate;
  - red when going up is worse: alerts raised, critical alerts raised, escalations, median resolution time;
  - grey for volume figures with no better direction: admissions, registrations, in care now, tasks created, reports received.

  These are set per metric in `METRICS`.
- **Percentage change** (Decision D-12): the number change is always shown; the % only when the previous value is above 0.

### Permissions and server changes

- `view_insights` is held by the Admin only. The `/api/insights/*` routes are hospital-level, not tied to one patient. Senior, Junior and Nurse get 403.
- `document_confirm_field` now keeps the old value in its audit entry, so corrections can be counted from that point on.

### Not built, and limits

- **Pack purchase history:** pack purchases aren't recorded one by one, so only the total bought is shown.
- **Demo data is from October,** so ages such as "oldest 55 days" are real ages against today's date.
- **HMIS colours are checked by tests only:** no hospital system is connected locally, so the browser shows No data.
- **Revenue at risk** uses demo bill data until a real billing feed exists.
- **Claim deductions** are not recorded anywhere, so the chart shows No data for them (approved).
- **"Today"** uses the hospital-local stored time; time-zone handling (Task 6) is still pending.

### Tests and build (commit b78881f)

- **Backend:** `pytest` gave **971 passed, 8 skipped, 0 failed**. All 8 skipped tests need the PostgreSQL clinical schema: 6 in `test_clinical_db_review.py`, plus `test_an_intake_recording_keeps_patient_keys_real_in_the_clinical_schema` and `test_order_repair_never_rewrites_events_on_postgresql`.
- **New tests:**
  - `test_claims_count_prepared_reviews_by_period_and_report_deductions_as_not_recorded`;
  - `/insights/claims` added to the Admin-only endpoint check;
  - the restored intake recording tests;
  - `test_registration_audio_intake_is_admin_only`.
- **Frontend:** the type check (`tsc --noEmit`) and `vite build` pass. The frontend has no unit-test runner.
- **GitHub CI on b78881f:** backend ✅ and frontend ✅ (2 / 2). CI's backend job also runs the PostgreSQL tests that skip locally.
- **Browser check** (headless Chrome, live app):
  - **Admin:** every item above, for Ravi, Priya and Arun.
  - **Senior:** Needs attention is still there; OPD and Ward round recording are still there.
  - **Screen widths:** the 6 Admin pages and both profiles at 1440, 820 and 390 px. No page scrolls sideways.
  - No JS errors.

### Tests and build at the first version (commit 286c97d)

- **Backend:** `pytest` gave **967 passed, 7 skipped, 1 failed**. The failure is the same `test_clinical_db_review.py::test_migration_reports_intake_captures_attached_to_a_missing_patient`, which needs `psycopg` (not installed locally) and is unrelated.
- **`test_insights.py`** (47 tests) covers:
  - permission refusal for each endpoint;
  - period boundaries and lining up with the previous period;
  - the ward filter and empty periods;
  - paging;
  - **every indicator at every status** (green, amber, red, target not set, no data), and the HMIS link going no data → green → amber → red;
  - the health endpoint and the discharge-blocker drawer;
  - All time.
- **Frontend:** `npm run build` passes.
- **Browser check** (headless Chrome, live app) as all 4 roles:
  - **Admin:** all 7 tiles show their status, "What is this?" and the provisional note appear, and every tile drawer opens with the report columns. Also checked: the chart tooltip, the day drawer with ‹ › and Back to chart, the ↑ ↓ keys, Filter › with the ward chip and "— not ward-specific", All time, and the period dropdown at 560 px.
  - **Senior:** the dashboard is unchanged, and the Admin tabs show "Not available".
  - **Junior and Nurse:** they can't open the Dashboard or the Admin tabs ("Not available").
  - No API errors and no page errors for any role.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
