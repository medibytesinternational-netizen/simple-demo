# AUD-09 remediation report: duplicate clinical records from simultaneous requests

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
The audit reported (without reproducing) that state changes read a status, check it, then write, with nothing stopping a
second request from passing the same check. I reproduced each path by forcing the race: a test gate holds two requests
just after the check, so both have passed it before either writes. Result on the unfixed code:

| Path | What happened with two simultaneous requests | Reproduced |
|---|---|---|
| Approve a draft (`drafts.approve_draft`) | the note was signed into the record **twice** | yes |
| Start a medicine (`medicines.place_order`) | **two active orders** for one drug | yes |
| Complete a task (`tasks.change_status`, `acknowledge`) | completed and charted twice (both answered 200) | yes |
| Acknowledge / complete a referral (`routes/referrals.py`) | two timeline events, two audit entries (both 200) | yes |
| Poll a finished recording (`transcription.save_transcript`, `create_report_draft`) | **two transcripts** and a second report draft | yes |
| Deliver the same inbound result twice (`integrations/ingest.py`) | the result stored **twice** | yes |

## The fix (one small helper, applied where reproduced)
New `backend/app/services/row_lock.py::lock_row(db, row)`: a no-op `UPDATE` that takes the row's lock (a row lock on
PostgreSQL, SQLite's single write lock), then re-reads the row. It is called right before the existing status check, so the
second request waits, then sees what the first committed and is refused or answered the way a sequential retry already is.
No rule, status, permission or message changed.

| File | Lock taken on |
|---|---|
| `services/drafts.py` `approve_draft` | the draft (a second approval now returns the already-signed note, like a sequential retry) |
| `services/medicines.py` `place_order` | the encounter, before the active-orders check (orders for one stay go one at a time) |
| `services/tasks.py` `acknowledge`, `change_status` | the task |
| `routes/referrals.py` acknowledge, complete | the referral |
| `services/transcription.py` `save_transcript`, `create_report_draft` | the transcription job, taken **after** the slow model call so the lock is never held during it |
| `integrations/ingest.py` | the patient, before the "already received" check |

Design points worth knowing: the lock is held until the request commits, so slow work (model calls, the MediBytes
network call) is deliberately done before it. On SQLite that lock is the whole database's write lock, so holding it
during a 60 s model call would have blocked every writer; that is why the transcription lock sits after those calls.

## Tests
- New `backend/tests/test_aud09_concurrent_requests.py` (7 tests, one per reproduced path, forced races).
- **Unfixed:** all 7 fail (SQLite and PostgreSQL). **Fixed:** all 7 pass on SQLite, PostgreSQL 18 plain schema, PostgreSQL 18 clinical schema, and PostgreSQL 18 clinical schema as the restricted application login (no superuser, no table ownership; it holds UPDATE on the locked tables).
- Full SQLite suite: **1413 passed, 60 skipped, 0 failed.**
- PostgreSQL 18 clinical schema, the 13 test files that exercise the changed code (medicines, referrals, tasks, progress notes, voice upload, integration, consult, transcription, AUD-02, AUD-03): **278 passed.**
- Not re-run: the full PostgreSQL suite and the restricted-login full suite (only the AUD-09 file was run there).
- I started Docker Desktop and only the `medibytes-pg18-test` container for this; both are stopped again. Port 5432 and the local PostgreSQL service were not touched.

## Not fixed in this step (needs your decision or was not reproducible here)
1. **Two "dose given" records for one order** (`medicines.record_administration`). A medicine is legitimately given several times a day, so the server cannot tell a double-click from a real second dose without a rule. Options: the browser sends a one-time request key per click and the server ignores a repeat (needs a new column or table and a frontend change), or a minimum gap between identical doses (a clinical threshold, which I will not invent). Patient-safety relevant; please decide.
2. **Alert acknowledge / dismiss** (`routes/alerts.py`). These have no state check at all: a second acknowledge overwrites who acknowledged and adds another audit entry, in sequence as well as at the same moment. Fixing it means refusing a repeat (a behaviour change). Not a race fix, so left.
3. **Lab review on PostgreSQL** (`routes/labs.py`). Two simultaneous reviews can create two `result_review` events. The usual lock does not work there because timeline events are write-once (a trigger refuses any UPDATE), so it needs a lock on another row; I did not ship that without being able to prove it, and it only affects the clinical PostgreSQL schema.
4. Draft reject/edit, document upload, and other state changes were not in the audit's list and were not examined.

## Risks
- A waiting request on SQLite waits up to SQLite's busy timeout (5 s by default). The locks are held only for short database work, so this should not be seen in normal use; a very busy single-file server could return "database is locked".
- The first request in a race now holds the lock longer (until commit); throughput for the same record is one at a time by design.
