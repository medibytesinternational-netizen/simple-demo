# MediBytes UX Implementation: Phases 0 to 4 (plus the gap-fix round)

Written for: the team lead and reviewers who approved `MediBytes_UX_Improvement_Proposal_15_12_26.pdf`.

Branch `feat/admin-tabs` (PR #16). Committed with the other completed work in the consolidation commit on PR #16. Front end only. No backend, API, route, permission, database, migration, audit or seed file was changed (section 11).
Source of truth: the PDF's mockups and descriptions. Mockups were compared by eye, not pixel by pixel.

---

## 1. Result in one table

| Count | Items |
|---|---|
| **Fully implemented and verified in a real browser** | 37 of 37. The four gaps from the first report (UX-02, 24, 32, 36) were closed in the gap-fix round (section 12). UX-36 stays flag-based by decision; range-based H/L needs clinical approval. |
| **Already implemented before this work (verified, not changed)** | UX-05 sticky strip, UX-07 Junior start page, UX-08 collapsed sidebar (icons, badges, tooltips, active item), and part of UX-18 (Approve primary, Reject/Dismiss caution on draft review, discharge, Dismiss) |
| **Pending approval or blocked** | One approval, not a blocker: **range-based H/L interpretation (UX-36) needs clinical approval** before any threshold logic is built. Nothing else is open (section 8). |
| **Not applicable** | UX-36 H/L: only the Labs tab holds lab values. The Admin gets no "Open on..." menu, no quick actions and no Phase 4 panels because the Admin cannot open those pages (proposal limits Admin to shared UX). |

Items marked `*` carried a limit in the first report; each is resolved in section 12 (the table below shows the current state).

---

## 2. The three approved Phase 1 decisions

| # | Decision | What was done | Verified |
|---|---|---|---|
| 1 | Orange badge is "Overdue tasks" | Key, tooltip and screen-reader label say "overdue tasks" (key text: "Orange: overdue tasks"). The count was never changed. | Sidebar key and tooltips in the browser (Nurse: Tasks 3). |
| 2 | No duplicate banner and toast | A success shows a toast only. The Tasks success banner and the ICU "recorded" notice now appear only in the offline preview build (`DEMO_MODE`), where there are no toasts. Page-level errors and important information banners stay (error banner on Tasks/Alerts, discharge blockers, missing-documentation banner). Nothing useful was removed. | Senior created a task: toast only, no banner. Nurse recorded a reading: toast only. |
| 3 | After a lost connection, never auto-replay an uncertain write | The toast says: "The request may or may not have reached the server. Before you try the action again, check the record to see whether it was saved, so it is not entered twice." "Try again" only calls `/auth/me` to check connectivity, then says "Nothing was sent again. Check whether your earlier action was saved before you do it again." Triggers for status 0 and for the proxy's "server unreachable". Typed text stays on screen. | Request blocked in the browser: toast shown, Try again made one `/auth/me` call and zero repeated writes. Backend test `test_ux_phase1` / `test_ux_phase2_4` pin that the toast never calls the write again. |

---

## 3. Phase 0 and Phase 1 summary

Baseline (before any change, all four roles): no 401/403 and no page errors; text under 12 px on 13 to 75 elements per page; placeholder contrast 3.64:1; sidebar badges had no tooltip or key.
Phase 1 delivered UX-03, 05, 06, 07, 12, 18, 19, 20, 23, 25, 28, 29, 30: destination-named buttons and an "Open on..." menu, ward/bed and status in the strip and sidebar, badge tooltips and key, filter chips (Tasks, Alerts), one primary action per panel, status as icon + word + colour, contrast raised to 5.6:1 and a 12 px floor, examples under fields, live character counter and "why disabled" line on discharge, success toasts, who-can-act notes, and the refusal and no-connection messages.

---

## 4. Phase 2 (Speed)

| What | How it works |
|---|---|
| **UX-01 Recent patients** | Up to 5 patient IDs in `sessionStorage` (`mb.recent.patients`). IDs only; names, ward and status are read live through the existing patient list, so no clinical data is stored. Shown in the sidebar (hidden when collapsed, current patient excluded) and at the top of Ctrl+K. Cleared on sign-out, on a 401 and on a role switch. |
| **UX-02 Ctrl+K** | Searches patients and the pages the role may open. "Patient > page" results appear when the query has a patient and a page word (for example "ravi lab"). Role-filtered by `canSee`. Page tiles show the existing badge counts. |
| **UX-09 Keyboard** | `g` then `d / p / a / t / l / m / i / c` navigates (only to pages the role may see). `j` / `k` move a row highlight. `/` focuses the table filter. Esc closes overlays. Ctrl+Enter presses the Save button of a data-entry form only. Single keys are ignored while typing or when a dialog is open. **No key approves, signs, dismisses or acknowledges.** A test scans the shortcut code for those words. |
| **UX-10 `?` overlay** | Role-relevant list (16 rows for clinical roles, 14 for Admin). |
| **UX-11 Quick actions** | Ctrl+K: record dose, record reading, upload document, record consent, start a draft. Each needs the real permission (`give_medicine`, `record_reading`, `upload_document`, `consent`, `clinical_draft`) and the page to be visible. It only opens the existing page and focuses the existing field. It never saves. |
| **UX-13 Table toolbar** | `useTable` + `TableToolbar`: text filter, up to 3 column filters, Clear. Works on loaded rows only; no new query. Used on Tasks, Labs, dose table, and the three dashboards. |
| **UX-37 Alert grouping** | Alerts split into "You can act on these" and "For awareness", with the sentence saying who can act (built from the existing `ACTION_HOLDERS` map). Compact one-line view by default, click to expand, "Show full cards" toggle. |

---

## 5. Phase 3 (Polish and learning)

| What | How |
|---|---|
| **UX-04** Breadcrumb | "Patient list > Ravi Menon > Chart" in the patient strip; the first two are links. |
| **UX-08** Collapsed sidebar | Verified: every item has a title, 4 badges stay visible, active item kept. |
| **UX-14** Row hover/focus | Whole-row highlight; global 2 px focus ring `#0b3a8c`. |
| **UX-15** Needs-action-first | Tasks (overdue, urgent, other, closed), Labs (unreviewed first), alerts (those the nurse can acknowledge first), dashboard attention list. The sort is written in the toolbar ("Sorted: needs action first"). Nurse patient list keeps its ward/bed order. |
| **UX-16** Sorting | `SortTh` with `aria-sort` and a triangle; numeric columns right-aligned; `sticky-head` tables. |
| **UX-17** Headings | Three heading levels; sentence-case page titles ("Hospital dashboard", "My work", "My shift"). |
| **UX-21** Technical IDs | Alert ID, ICU source ID, draft event ID and claim IDs are small and secondary; click copies and shows "Copied". |
| **UX-22** Escalation | Chip "Escalated, level N"; the full sentence is in the hover text and for screen readers. |
| **UX-24** Forms | ICU form: Value and Unit side by side, "Now" resets the time (the existing valid action), "Use your last entry: <device>" appears only after a real earlier reading and fills only when clicked. Nothing is autofilled. |
| **UX-26** Abbreviations | Hover help for IPNO, DISC.DT, DRNAME, PATIENTID, REGNO, MRN, OD, BD, TDS, QDS, PRN, STAT. |
| **UX-27** Clear vs Print/View | Discharge: "Clear screen" is a separate ghost button; it only blanks the on-screen grid. |
| **UX-31** Loading | Skeleton rows; "Updated hh:mm" shown only from the real fetch time; Refresh button. |
| **UX-32** Empty states | Say why it is empty and link to the next step (only if the role can open it). Discharge blockers link to "Open clinical alerts", "Open tasks", "Open medicine check". |
| **UX-33** Tour | 4 steps (2 shared, 1 role-specific, 1 shortcuts and colours), Skip, Back, Next, Done. Stored in `localStorage` (`mb.tour.<userId>`); replay from the Workspace menu. No API call, no database change. |
| **UX-34** Page purpose | One line under each panel title. |
| **UX-35** Demo-only | "DEMO ONLY" chip beside the local demo role switch; "Demo only" note before the reset cards. Local demo login restrictions unchanged. |
| **UX-36** H / L | Shown only when the stored server flag is "high" or "low". No range is parsed from text. |

---

## 6. Phase 4 (Dashboards)

Same patterns on Senior (shared Dashboard), Junior (My work) and Nurse (My shift). They still use `/api/my-work`; no new endpoint, and no other role's data. Added: sentence-case title, a purpose line per panel, table toolbar and sortable sticky headers, needs-first order, "Updated hh:mm" + Refresh, empty states with next-step links, status icons and key, and "Open on..." menus. Admin dashboard content, tabs, MediBytes Performance and user/role management are untouched; Admin gets only the shared look (text size, headings, focus ring).

---

## 7. Tracking table UX-01 to UX-37

Files are under `frontend/src/` and all are in the consolidation commit. Shared files used by many rows: `styles/ux.css`, `components/ux.tsx`, `components/tableTools.tsx`.
Test column: B = real-browser run (Chrome, scripts `ux*.mjs`, all four roles unless said); T = backend test that reads the front-end source.
Full results are in section 9.

| ID | Requirement | Phase | Status | Files changed | Test performed | Exact result | Browser verification | Limitations |
|---|---|---|---|---|---|---|---|---|
| UX-01 | Recent patients in sidebar and Ctrl+K, IDs only, session only | 2 | Done | `components/recents.ts`, `useRecents.ts`, `RecentPatients.tsx`, `Launchpad.tsx`, `Chrome.tsx`, `api.ts` | B, T (`test_ux_phase2_4`) | sessionStorage only; cleared with sign-out | Second patient appears as "Ravi Menon, Ward 4B / Bed 12, Critical"; click switches; sign-out empties `mb.recent.patients` | Needs 2 patients to show; tested with a patient registered in a scratch DB |
| UX-02 | Ctrl+K: patients, "Patient > page", role-filtered, badge counts | 2 | Done | `Launchpad.tsx`, `Shell.tsx` | B | "ravi" gives Patients + Patient > page; "ravi lab" narrows to Lab results; Esc closes | All four roles | Counts also show on "Patient > page" rows, but only for the patient who is open now (section 12) |
| UX-03 | Destination-named buttons, "Open on..." | 1 | Done | `Dashboard.tsx`, `JuniorMyWork.tsx`, `NurseMyShift.tsx`, `ux.tsx` | B | Menu has 6 items for Senior | Senior, Junior, Nurse; Admin has none by design | Admin has no menu |
| UX-04 | Breadcrumb in the patient strip | 3 | Done | `Chrome.tsx`, `Shell.tsx`, `ux.css` | B | "Patient list > Ravi Menon > Chart" | `p34-nurse-breadcrumb.png`, Senior discharge | Only on patient pages |
| UX-05 | Ward/bed beside name, strip stays visible, status chip | 1 | Done (strip already existed) | `Chrome.tsx`, `ux.css` | B | Strip stayed at top after a 700 px scroll | All roles | "Stable" not shown (would be a clinical statement) |
| UX-06 | Badge tooltip and key | 1 | Done | `Chrome.tsx`, `ux.css` | B | Tooltips and key present | Nurse, Senior | Key hidden when no badge |
| UX-07 | Junior `/dashboard` goes to My Work | 1 | Already done | none | B | Lands on "My work" | Junior | None |
| UX-08 | Collapsed sidebar keeps icons, badges, tooltips | 3 | Already done, verified | none (CSS tweak only) | B | All items have title; 4 badges visible; active item kept | Senior | Corner badge is 9.5 px on purpose |
| UX-09 | G-keys, J/K, `/`, Esc, Ctrl+Enter in data-entry forms only | 2 | Done | `shortcuts.tsx`, `Shell.tsx`, `Tasks.tsx`, `IcuReadingForm.tsx`, `MedicineOrders.tsx` | B, T | `g t` goes to /tasks, `g d` to /dashboard, `/` focuses filter, J/K highlight a row. Ctrl+Enter in the nurse reading form posted `/icu/readings` once. Ctrl+Enter in the discharge reason field posted nothing | Senior, Nurse | Ctrl+Enter works only in forms marked `data-entry-form` (Tasks, ICU, Give dose) |
| UX-10 | `?` overlay | 2 | Done | `shortcuts.tsx`, `ux.css` | B | 16 rows clinical, 14 Admin | All four roles | None |
| UX-11 | Quick actions open existing forms, permitted only | 2 | Done | `Launchpad.tsx`, `Shell.tsx`, `Notes.tsx`, `IcuReadingForm.tsx`, `MedicineOrders.tsx`, `Documents.tsx` | B, T | Senior: upload, consent, draft. Junior: reading, upload, consent, draft. Nurse: dose, reading, upload. Admin: none. "Record reading" landed on `/notes?tab=icu` with focus on the first field | All four roles | Only opens and focuses; never saves |
| UX-12 | Counters as filter chips | 1 | Done | `Tasks.tsx`, `Safety.tsx`, `Notes.tsx`, `ux.tsx` | B | Urgent chip 3 to 2 rows; Warning chip 5 to 1; Labs "1 To review / 5 Reviewed" | Senior, Junior, Nurse | Loaded rows only |
| UX-13 | Table toolbar: text filter, up to 3 filters, clear | 2 | Done | `tableTools.tsx`, `Tasks.tsx`, `Notes.tsx`, `MedicineOrders.tsx`, 3 dashboards | B | "N of M shown" updates; Clear restores | Senior, Junior, Nurse | Loaded rows only |
| UX-14 | Row hover and focus | 3 | Done | `ux.css` | B | Row highlight; global 2 px focus ring | Senior, Nurse | Row's own button remains the way to act |
| UX-15 | Needs-action-first with the sort shown | 3 | Done | `tableTools.tsx`, `Tasks.tsx`, `Notes.tsx`, `Safety.tsx`, dashboards | B | Toolbar says "Sorted: needs action first" | All clinical roles | Nurse patient list keeps ward/bed order (no "needs action" status there) |
| UX-16 | Sortable columns, right-aligned numbers, sticky headers | 3 | Done | `tableTools.tsx`, `ux.css`, `Notes.tsx`, `Tasks.tsx`, dashboards | B | `aria-sort` and triangle toggle; Due sort up; on Labs (36 rows) header moved 382 px to 103 px after a 400 px scroll, i.e. it stuck under the top bar | Senior | Sticky tested on Labs only; ancestors checked (only `content-scroll` scrolls) |
| UX-17 | Three heading levels, sentence-case titles | 3 | Done | `PageHeader.tsx`, `sentenceCase.ts`, pages, `ux.css` | B | "Hospital dashboard", "My work", "My shift" | All | Admin dashboard panel titles unchanged |
| UX-18 | One primary action | 1 | Done (part existed) | `Tasks.tsx`, `Safety.tsx`, `Notes.tsx`, `DraftReview.tsx`, `SignPanel.tsx` | B | Acknowledge, Start, Accept, Mark reviewed primary; Reject, Dismiss caution | Senior, Junior, Nurse | Labels and confirmations unchanged |
| UX-19 | Status not by colour alone | 1 | Done | `ux.tsx`, `ux.css`, dashboards | B | Glyph + word + colour; key under tables | All | None |
| UX-20 | Contrast and 12 px floor | 1 | Done | `tokens.css`, `legacy.css`, other CSS | B | Text under 12 px: 0 on all 20 measured pages (was 13 to 75). Grey 5.64:1 | All four roles | SVG chart numbers (9 and 11 px) and the collapsed badge left small |
| UX-21 | Technical IDs small, copy on click | 3 | Done | `ux.tsx` (`CopyId`), `Safety.tsx`, `Notes.tsx`, `DraftReview.tsx`, `ClaimReviewView.tsx` | B | Click shows "Copied" | Senior | Applied to alert, ICU source, draft event and claim IDs only |
| UX-22 | Escalation chip, full sentence on hover | 3 | Done | `Tasks.tsx`, `ux.css` | B | Text "Escalated, level 2"; hover text holds the full sentence | Senior | Junior has no escalated task in the data, so not seen on Junior |
| UX-23 | Examples under fields, not placeholders | 1 | Done | `Tasks.tsx`, `IcuReadingForm.tsx`, `DraftReview.tsx` | B | Fields empty; "For example: Heart rate" under | Senior, Nurse | None |
| UX-24 | Value+unit, Now, last-entry chip, no autofill, server message under field, inputMode | 3 | Done | `IcuReadingForm.tsx`, `ux.css` | B | Value+Unit side by side; Now resets the time; chip appears only after a real reading and fills only the Device field when clicked | Nurse | inputMode is a numeric keypad hint for ventilator, infusion and intake/output only; vitals stay text so 120/80 can be typed (section 12) |
| UX-25 | Live counter, why a button is disabled | 1 | Done | `SignPanel.tsx`, `ux.css` | B | "0 of at least 10", then 14 and 30: Approve enabled | Senior, Junior | Tested on a draft created in a scratch DB |
| UX-26 | Abbreviation help | 3 | Done | `Abbr.tsx`, `Discharge.tsx`, `MedicineOrders.tsx`, `PatientDrawer.tsx` | B | OD = once daily, PRN = as needed, BD = twice daily, IPNO = inpatient number, DISC.DT = discharge date | Senior, Nurse | Meanings are standard expansions; QDS and others included |
| UX-27 | Clear separate from Print/View | 3 | Done | `Discharge.tsx` | B | "Clear screen" is its own ghost button; only blanks the grid | Senior (`p34-senior-discharge.png`) | None |
| UX-28 | Success feedback | 1 | Done | `feedback.ts`, `Toaster.tsx`, `api.ts` | B | Toast on task, alert, dose, reading, draft, document | Senior, Nurse | Time shown only if the response has one |
| UX-29 | Who-can-act notes | 1 | Done | `session.ts`, `ux.tsx`, `Safety.tsx`, `SignPanel.tsx`, `Notes.tsx` | B, T (`test_ux_phase1`) | Map equals `PERMISSIONS` | Junior, Nurse | None |
| UX-30 | Refusal and no-connection messages | 1 | Done | `Toaster.tsx`, `api.ts` | B, T | See section 2, decision 3 | Nurse, Senior | 403 and outage were simulated in the browser, not real |
| UX-31 | Skeletons, "Updated hh:mm", Refresh | 3 | Done | `RefreshBar.tsx`, `parts.tsx`, `tableTools.tsx`, `Notes.tsx` | B | Updated time from `dataUpdatedAt`; Refresh refetches | Senior, Junior, Nurse | Admin keeps its own "Data as of" |
| UX-32 | Empty states, discharge-blocker links | 3 | Done | `ReadinessPanel.tsx`, `PageLink.tsx`, pages, dashboards | B | Links "Open clinical alerts", "Open tasks", "Open medicine check" shown only when the role can open them | Senior, Junior | Links for 4 of 5 documents; "Procedures documented" has no page of its own in the server's checklist, so no link (section 12) |
| UX-33 | First-use tour, skip, replay | 3 | Done | `Tour.tsx`, `Shell.tsx` | B, T | Shown once per user; 4 steps; Done stores `mb.tour.<id>`; no tour on reload; replay from Workspace | All four | Stored per browser, not per account on the server (no DB change, as required) |
| UX-34 | One-line page purpose | 3 | Done | pages, `parts.tsx`, `PageHeader.tsx` | B | 4 purpose lines on each of Senior, Junior, Nurse dashboards | All | Admin dashboard intentionally without |
| UX-35 | Identify demo-only controls | 3 | Done | `Chrome.tsx`, `Shell.tsx`, `ux.css` | B | "DEMO ONLY" chip, "Demo only" note | Local demo | Local-demo restrictions unchanged |
| UX-36 | H/L from structured values only | 3 | Done (flag-based by decision) | `Notes.tsx`, `ux.css` | B, T | Marker count H x5, L x1 from stored flag | Senior, Junior | Uses the server-stored `flag`; `reference_range` is free text, so no threshold is parsed. Labs without a stored flag show no marker. Range-based interpretation needs clinical approval (section 12) |
| UX-37 | Alert grouping, compact, who-can-act | 2 | Done | `Safety.tsx`, `session.ts`, `ux.css` | B | Senior "You can act on these (4)"; Junior "(1)" and "For awareness (3)" | Senior, Junior, Nurse | Default is compact; toggle gives full cards |

---

## 8. Open items and limits (not hidden)

Approval needed:
1. **UX-36, range-based H/L.** Not built and not to be built without clinical approval: `reference_range` is free text, and any threshold or "outside range" rule is a clinical decision. Until approved, the marker uses only the server-stored flag.

Limits that remain (none blocks an item):
2. 403 refusal toast and no-connection toast were tested by making the browser answer 403 or abort the request, not by a real server refusal or outage.
3. The tour is remembered per browser (localStorage), not per account on the server.
4. Seed data has no discharge draft, and the seed patient has every required document; the discharge counter and the missing-documentation links were tested on a draft and on a patient registered in a scratch database.
5. The Junior has no escalated task in the data, so the escalation chip was seen on Senior only.
6. Sticky headers were tested on Labs only (the one long table).
7. The type scale (`xs` 12 px, `sm` 13 px) applies app-wide; I looked at the 20 measured pages and the discharge, ICU and tour screens, not every page.
8. The `inputMode` keypad hint was checked as an attribute in Chrome; I did not test it on a phone.

---

## 9. Tests run and exact results

| Check | Result |
|---|---|
| `npx tsc --noEmit` | clean, exit 0 |
| Production build | built, no errors |
| `VITE_DEMO_MODE=true` build | built, no errors |
| `test_ux_phase1.py` + `test_ux_phase2_4.py` | 12 passed (4 + 8) |
| **Full backend suite, SQLite** | **1852 passed, 60 skipped, 0 failed** (1844 + 8 new) |
| Front-end unit tests | none exist in this repo |
| **PostgreSQL** | **Not run.** No database change was made. I did not claim any PostgreSQL result. |
| Real browser, all four roles | 20 pages measured: text under 12 px = 0; no 401/403 and no page errors for Senior, Junior, Nurse, Admin |

What the 8 new Phase 2 to 4 tests pin: Ctrl+Enter only presses `[data-save]` inside `[data-entry-form]` and that attribute appears in three files only; no shortcut names a sensitive action; quick actions use real permissions and real nav ids; go-key pages exist; recents are session-only and cleared; the tour makes no API call; H/L uses only the stored flag; the toast never replays a write.

Role rules checked in the browser: Junior has Mark reviewed but no sign-off; Nurse has no Mark reviewed and no Dismiss; Admin has no clinical actions and no quick actions; patient-access rules unchanged (no new request was added).

---

## 10. Screenshots (`docs/reports/ux-screenshots/`, 145 files; the 20 intermediate `after2-*` images were left out)

- Before: `before-<role>-<page>.png` (20 pages).
- After Phase 1: `after3-<role>-<page>.png` plus the named `after-*` images listed in the earlier report.
- Final, after Phases 2 to 4: `final-<role>-<page>.png` (all 20 pages).
- Phase 2: `p2-<role>-palette-empty`, `p2-<role>-palette-ravi`, `p2-<role>-shortcuts`, `p2-<role>-tasks-filter`, `p2-<role>-recents-sidebar`, `p2-senior-alerts-grouped`, `p2-senior-alerts-expanded`, `p2-junior-alerts-grouped`, `p2-junior-labs`.
- Phases 3 and 4: `p34-*` (breadcrumb, tour, discharge, dashboards, abbreviations) and `p34-sticky-header.png`.

---

## 11. Confirmation

Backend APIs, routes, role permissions, patient access, database, migrations, audit logging, approval, sign-off and discharge workflows, clinical wording and confirmation/reason rules were **not changed**. Checked by file time against the baseline taken before Phase 1: under `backend/` the only files newer are the two new tests, `backend/tests/test_ux_phase1.py` and `backend/tests/test_ux_phase2_4.py`. `Shell.tsx` and `Chrome.tsx` stay ASCII-only (checked). No `.env`, upload, database or `audit/` file was touched.

The scratch demo database used for the browser checks is outside the repo and holds test data created during testing.

---

## 12. Gap-fix round (the four items from section 8 of the first report)

Front end only. Files: `components/Launchpad.tsx`, `features/f07/IcuReadingForm.tsx`, `features/f09/ReadinessPanel.tsx`, `components/RecentPatients.tsx` (one small fix, below), and three new tests in `backend/tests/test_ux_phase2_4.py`. No API call, route, permission, database or clinical rule was added or changed.

| ID | What changed | Browser result (scratch demo data, all four roles) |
|---|---|---|
| **UX-02** | A "Patient > page" result now shows the existing sidebar count (red alerts, blue lab results to review) on the row, using the `counts` the shell already holds. Those counts are for the patient who is **open now**, so only that patient's rows show them; another patient's row shows none (we do not have his numbers and no request was added). Only pages the role may open are listed, as before. | "ravi alerts": Clinical alerts **4**, Lab results **1**, identical to the sidebar badges for Senior, Junior and Nurse. Admin: Clinical alerts **4**, no Lab results row (Admin cannot open it). "test recent" (not the open patient): 6 rows, 0 counts, every role. |
| **UX-24** | (a) The server's own message is shown as written under the field it is about: "A numeric value needs a unit" under **Unit**; any other "value ..." message (for example "value is too long") under **Value**; anything else beside the Record button. It uses the existing `field-error` style, `role="alert"` and `aria-invalid`, and clears when the user edits. (b) This also fixes a gap from Phase 1: with the success notice now hidden outside the preview (Decision 2), a server refusal had no visible text. (c) `inputMode="decimal"` for **Ventilator, Infusion, Intake and output**; text for Vital signs, Neuro, Lines, Skin, Medication, because those can hold "120/80" or words. It is a keypad hint only: no `pattern`, no `maxLength`, validation untouched. | Junior and Nurse: typed Heart rate, value `1_0` (the browser's number test passes it, Python's does not), left Unit empty, pressed Record. The **real server** answered 422 and "A numeric value needs a unit" appeared under Unit; typing in Unit cleared it. A stand-in 422 "value is too long" appeared under **Value** (stand-in because no real input reaches that rule). inputMode by type: vitals text, ventilator decimal, infusion decimal, intake_output decimal, neuro text, skin text. Senior and Admin have no ICU form (no `record_reading`), confirmed. |
| **UX-32** | The "Missing documentation blocks discharge" banner links to the page that writes each missing document, using the same pages the server's own progress checklist names (`routes/progress.py`): Consultation note, OPD consultation; Admission assessment, Admission assessment; Round handover, Ward round; Laboratory results, Lab results. A link appears only if the role may open that page. **"Procedures documented" has no link**: the server's checklist names no page for it and I did not guess one. The banner and the discharge logic are unchanged. | On a patient with nothing documented: Senior and Junior 4 links; Nurse 2 (Ward round, Lab results); Admin 3 (no Lab results). Clicking "Open Ward round" went to `/notes?tab=round`. The seed patient has all documents, so no banner (as before). |
| **UX-36** | No range-based code was added. The H/L marker still uses only the server-stored flag (`high` or `low`). A test pins that no range is parsed from `reference_range`. | Labs: H x5, L x1 from the stored flag (unchanged). |

**Approval requirement (UX-36):** to show H/L from a reference range, a clinician must approve how a range is read (units, one-sided ranges, ranges that depend on age or sex, "critical" levels) and who owns the rule. Until then the markers come only from the flag the server stores.

**One extra fix found while testing (my own UX-01 code):** on a fresh sign-in, before any patient had been picked by hand, the open patient listed himself under "Recent patients". `RecentPatients` now also excludes the patient the app already has open. Checked: fresh sign-in shows none; after opening a second patient, the first appears.

### Tests for this round

| Check | Result |
|---|---|
| `npx tsc --noEmit` | clean, exit 0 |
| Production build | built, no errors |
| `VITE_DEMO_MODE=true` build | built, no errors |
| `test_ux_phase1.py` + `test_ux_phase2_4.py` | **15 passed** (4 + 11; three new: discharge links match the server's own pages, ICU error and inputMode with no `pattern`/`maxLength`, Ctrl+K counts only for the open patient with no new request) |
| Full backend suite, SQLite | **1855 passed, 60 skipped, 0 failed** (1852 + 3 new) |
| Real browser, Senior, Junior, Nurse, Admin | no 401/403 and no page error in any role during the Ctrl+K, ICU and Discharge checks |
| PostgreSQL | **Not run.** No database change. |
| Backend preserved | only `backend/tests/test_ux_phase1.py` and `test_ux_phase2_4.py` are newer than the pre-UX baseline; `Shell.tsx` and `Chrome.tsx` still ASCII |

Screenshots: `ux-screenshots/gap-<role>-palette-counts.png`, `gap-junior-icu-unit-error.png`, `gap-nurse-icu-unit-error.png`, `gap-junior-icu-value-error.png`, `gap-nurse-icu-value-error.png`, `gap-<role>-pat_f16effd9f53f-discharge-banner.png`.
