# AUD-11 remediation report: only the newest 1000 events were used

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
Nine places called `list_events(..., limit=1000)`, which returns the newest 1000 events of a stay: the state that feeds the
rules, discharge readiness, claims, leakage, the AI context, the hospital dashboard and the ICU sheet. A device reading
arrives about once a minute, so a long ICU stay passes 1000 events in under a day and the admission orders, home medicines,
labs and notes drop out of what those screens and rules see. Reproduced: after 1100 newer readings, `get_state` had no
active medicines or labs, the metformin rule found nothing, and discharge readiness reported the admission note and consult
note as missing.

## Decision (yours)
"Everything except device readings, no cap." No rule, threshold or clinical wording changed.

## What changed
- `services/timeline.py::list_events` has a new `device_limit` argument. When set, every event that is not a device reading
  is returned in full, and only the newest `device_limit` readings are kept. Both the database path and the dashboard
  prefetch path do this. Without it nothing changes: other callers keep the default cap of 300.
- All nine `limit=1000` callers now pass `device_limit=1000`: `timeline.get_state`, `approval/f09_discharge.py`,
  `claims.py`, `leakage.py`, `context.py`, `routes/hospital.py` (two places), `routes/icu.py` (flow sheet).
- `routes/icu.py::record_reading` duplicate check no longer scans a window. It asks for readings at exactly that moment
  (a reading is stored at the time it was taken), so a duplicate of an old reading is caught however old.

## Tests
- New `backend/tests/test_aud11_event_window.py` (8 tests, builds a stay with a metformin order, an eGFR and 1100 newer
  readings). Run against the old code, 5 failed for the bug (no `device_limit`; no active medicines; rule R1 silent; discharge readiness
  missing the admission note); the old-duplicate test failed there only on a wrong role in my test (403), so I did not see it
  fail for the real reason. All 8 pass now.
- Full SQLite suite: **1648 passed, 60 skipped, 0 failed**.
- PostgreSQL was not run for this change. The new queries are plain filters (`type = / != 'device_reading'`).

## Left as it was (stated, not changed)
- The ICU flow sheet and the trend list in the state still show only the newest 1000 device readings of a stay. You chose
  that. A stay with more readings than that shows its latest 1000 on the sheet.
- Events of other kinds have no cap at all now. One stay can hold only as many orders, notes and labs as people write, so
  this is small next to readings; I did not measure it on a very large stay.
- Other `list_events` callers that use the default cap of 300 (timeline screens) were not part of this finding.
- A device reading that is not approved is still not read (same as before).
