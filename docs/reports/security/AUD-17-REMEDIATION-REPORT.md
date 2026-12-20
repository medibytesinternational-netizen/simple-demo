# AUD-17 remediation report: consent written to the wrong patient's visit

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
`POST /patients/{patient_id}/consents` takes the patient from the URL. When no `encounter_id` was given it chose the visit with
`get_encounter(db)`, which belongs to the *open* patient (the `X-Patient-Id` header), not the URL's patient. With patient A
open, posting a consent for patient B (no visit id) created a consent event for B on A's visit, and the reverse. A consent
event is what lets audio be captured, so the wrong visit could show consent for a recording that never had it. (An explicit
`encounter_id` was already checked in Phase 3; this was the default path.) Reproduced: both directions landed on the other
patient's visit.

## What changed
- `services/timeline.py::get_encounter` takes an optional `patient`. Without it nothing changes for any of its ten callers.
- `routes/meta.py::record_consent` passes the URL's patient, so the default visit is that patient's active (else latest) visit.
  A patient with no visit is refused (the existing error), never given another patient's.

## Tests
- New `backend/tests/test_aud17_consent_visit.py` (4 tests, using the two-patient fixture from the Phase 3 tests): B's consent
  with A open lands on B's visit; A's with B open lands on A's; each patient's own default still works; a patient with no
  visit is refused and nothing is written. 3 failed before the change (the consent landed on the other patient's visit, and a
  visitless patient was given a visit), all 4 pass now.
- Full SQLite suite: **1710 passed, 60 skipped, 0 failed**. PostgreSQL not run (no SQL changed).

## Found, not changed (same cause, not part of this finding)
`GET /patients/{patient_id}` and `GET /patients/{patient_id}/state` in the same file also call `get_encounter(db)`, so with
another patient open they build patient A's state from patient B's visit. That is a read, not a write, and it is not in the
audit list, so I left it. The same one-argument fix applies; say the word and I will do it with its own test.
