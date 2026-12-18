# Phase 0 completion report: Baseline, test environment and decisions

> Written during the database modernisation phases and copied here unchanged except that local machine paths are replaced by placeholders. Git status, HEAD and test-count figures describe the state at that time (before the consolidated commit), not the final branch.

Date: 15 Dec 2026 · Plan: `MediBytes-database-phased-plan.md` (Phase 0) · Source review: `technical-medibytes-database-2026-12-14.md`
Branch: `feat/admin-tabs` at `b78881f` · Pull request: none (Phase 0 changes no code) · Status: **waiting for team-lead review**

## Summary

- All 8 backend tests that are skipped on SQLite **pass on PostgreSQL 18**. The full suite passes on SQLite (971 passed, 8 skipped) and on PostgreSQL 18 (971 passed, 8 skipped). The schema checks (`verify.sql`, `coverage.sql`, migrations up/down/up) also pass.
- Test database: a **throwaway PostgreSQL 18.7 server** created in a temporary folder with the PostgreSQL already installed on this laptop. Docker was not running, so no container was used. Decision #3 asked for Docker, so the lead should confirm this alternative is acceptable.
- Latency: on the small demo data set (1 patient, 37 events), every measured API route answered in **under 26 ms at p95**. The database itself spent about 0.2 ms per request. **These are laptop numbers on tiny data, not production numbers.**
- **New finding (important for Phase 6):** while the app waits for the AI model, it keeps a database connection open inside a transaction. For discharge summaries that transaction has **already locked the hospital's credit-balance row**, so a second AI request that charges credits would wait behind it for up to 45–90 s. This was proven at runtime.
- **File bytes:** files go **to** the database in binary (1× their size) but come **back** as hex text (2× their size). Re-saving a file costs 3× its size on the wire.
- Decisions: only #1 (the plan) is approved. The other 21, including the base branch (#2), are still pending.

## 1. Repository and branch baseline

| Item | Value |
| --- | --- |
| Repository | `<repo>` |
| Remote | `origin` → `https://github.com/medibytesinternational-netizen/simple-demo.git` |
| Current branch | `feat/admin-tabs` (tracking `origin/feat/admin-tabs`, in sync) |
| HEAD | `b78881fccb5d5f2cbc3eee035a3962ab269c8ca9` "feat: Admin dashboard fixes from the team lead review" |
| Working tree | Clean: no modified, staged or untracked files; no stashes. Nothing was overwritten or discarded. |
| PR #16 (`feat/admin-tabs` → `database`) | **Included**: HEAD is the PR head. GitHub shows it **open, not merged**. |
| PR #15 (`feat/role-permissions` → `database`) | **Included**: its head `f219ea9` is an ancestor of HEAD (merged into this branch by `4acb612`). GitHub shows it **open, not merged**. |
| `database` branch (`origin/database`) | `fc117a5`. It is an ancestor of HEAD, so this branch = `database` + #15 + #16. |

Recent commits: `b78881f`, `7426c1c`, `818858f`, `4acb612` (merge of #15), `f219ea9`, `286c97d`, `56cf111`, `d1818d3`, `67df29d`, `fc117a5` (= `database`).

Neither PR has been merged into `database`. Every Phase 0 result below is for `feat/admin-tabs` at `b78881f`, not for `database`.

## 2. PostgreSQL test-environment status

| Check | Result |
| --- | --- |
| Docker | Client 29.2.0 installed. **Engine not running** (`dockerDesktopLinuxEngine` pipe not found; Docker Desktop and its WSL distro are stopped). No container was started. |
| Local PostgreSQL | PostgreSQL **18.7** installed at `C:\Program Files\PostgreSQL\18` (not on PATH). Its Windows service `postgresql-x64-18` is running on port 5432. |
| Existing service on 5432 | **Not touched.** It may hold real or personal data, so no connection was made to it. It was still running, same process, at the end. |
| Throwaway server used | A **new, separate** cluster created with that install's `initdb` in the session's temporary scratch folder. It listened on `127.0.0.1:55432` only (not on the network), with test data only and no production credentials. It was **stopped** at the end of Phase 0. |
| Settings (test server only) | `shared_preload_libraries = 'pg_stat_statements'`, `pg_stat_statements.track = all`, `log_min_duration_statement = 200` (the planned 200 ms slow-query log), `logging_collector = on`. |
| PostgreSQL 18 | Yes: same major version as CI (`postgres:18`). |

**Approval note:** decision #3 was "use a Docker PostgreSQL container". Docker was unavailable, so the local install was used instead, in a disposable folder. If the lead prefers Docker only, Phase 0's PostgreSQL results can be re-run in a container once Docker Desktop is started.

## 3. Results of the eight PostgreSQL-specific tests

All 8 tests skipped on SQLite were run by name against the throwaway PostgreSQL 18 with the clinical schema (`TEST_CLINICAL_SCHEMA=1`), as CI does. **8 passed, 0 failed, 0 skipped (6.44 s).**

| # | Test | Why it skips on SQLite | Result on PostgreSQL 18 |
| --- | --- | --- | --- |
| 1 | `test_clinical_db_review.py::test_restart_keeps_an_admins_changes_to_seeded_staff` | needs the clinical PostgreSQL schema | Passed |
| 2 | `test_clinical_db_review.py::test_staff_load_in_a_fixed_order_whatever_the_table_returns` | needs the clinical PostgreSQL schema | Passed |
| 3 | `test_clinical_db_review.py::test_reviewing_a_lab_twice_records_one_review_and_a_true_audit_entry` | needs the clinical PostgreSQL schema | Passed |
| 4 | `test_clinical_db_review.py::test_running_migrations_inside_the_app_keeps_existing_loggers` | needs the clinical PostgreSQL schema | Passed |
| 5 | `test_clinical_db_review.py::test_migration_tool_refuses_a_database_that_already_holds_a_tenant` | needs the clinical PostgreSQL schema | Passed |
| 6 | `test_clinical_db_review.py::test_workers_starting_together_on_an_empty_database_all_start` | needs the clinical PostgreSQL schema | Passed |
| 7 | `test_patient_registration.py::test_an_intake_recording_keeps_patient_keys_real_in_the_clinical_schema` | clinical PostgreSQL schema only | Passed |
| 8 | `test_patient_registration.py::test_order_repair_never_rewrites_events_on_postgresql` | PostgreSQL only | Passed |

All suites run in Phase 0:

| Suite | Database | Result |
| --- | --- | --- |
| Full backend suite | SQLite (default) | **971 passed, 8 skipped**, 0 failed (84.7 s). The 8 skipped are the tests above. |
| Full backend suite, CI step "Backend tests on PostgreSQL 18" | PostgreSQL 18, plain schema | **971 passed, 8 skipped**, 0 failed (92.4 s). Skipped: the 7 clinical-schema tests, plus `test_order_repair…` at line 409, which is SQLite-only by design. |
| CI step "Clinical schema app smoke tests" (4 files) | PostgreSQL 18, clinical schema | **68 passed, 1 skipped**, 0 failed (20.3 s). Skipped: the SQLite-only test at line 409. |
| The 8 PostgreSQL-only tests, by name | PostgreSQL 18, clinical schema | **8 passed** |
| `verify.sql` on the seed data | PostgreSQL 18 | Passed |
| `coverage.sql` (979 captured tests) and `tools/coverage.py` | PostgreSQL 18 | Passed |
| `alembic upgrade head` → `downgrade base` → `upgrade head` | PostgreSQL 18 | Passed (0001 → 0008 and back) |
| Frontend type check (`tsc --noEmit`) | — | Passed |
| Frontend build (`vite build`, output to the scratch folder) | — | Passed (only the usual chunk-size warning) |

**Windows-only note (not a code defect):** the first attempt at the schema checks failed with `invalid byte sequence for encoding "UTF8"`. On Windows, Python wrote the generated SQL in the Windows code page instead of UTF-8 (a superscript ² and an em dash). Re-run with `PYTHONUTF8=1` on fresh databases, every check passed. CI runs on Linux (UTF-8) and is not affected. Developers running these tools on Windows need `PYTHONUTF8=1`.

## 4. Performance measurements

**Test conditions**

- Machine: developer laptop, Windows 11, Intel 12-thread CPU. The app, the database and the load client all ran on the same machine.
- App: one `uvicorn` process (one worker) on `127.0.0.1:8020`, on throwaway database `phase0_perf`. `LLM_MODE=cached` and all AI and transcription keys empty, so no external calls.
- Data: the demo "rehearsal" data set after `POST /api/demo/reset?mode=rehearsal`: **1 patient, 2 encounters, 37 timeline events, 4 tasks, 6 alerts, 1 document, 45 audit entries**. For the two draft routes, one discharge draft was generated in cached mode on the throwaway database.
- Method: sequential HTTP GET with a keep-alive client; **3 warm-up + 30 measured requests per route**. Time = full request round trip measured by the client. p95 is the 95th percentile of the 30 samples. The user header is Admin (`u_meera`), or Senior (`u_arjun`) where Admin gets 403.
- Scope: **54 of the 57 API GET routes measured**: 51 valid rows in the main run plus 3 measured separately once a draft existed. One main-run row, `/api/drafts/{draft_id}`, was discarded because no draft id existed then, so it actually called `/api/drafts/`; it was re-measured with a real id. POST/PUT routes were not measured, because they change data and charge credits.

**Limitations.** These numbers come from a laptop, with a single user and a tiny data set. They are a **baseline for comparing later phases on the same setup, not production performance**. They do not show how routes scale with hundreds of patients or thousands of events. A run on a larger copied data set would be a separate, approved step.

**Latency per route (ms)**

| Route (GET) | As | p50 | p95 | max |
| --- | --- | --- | --- | --- |
| `/api/hospital/dashboard` | Admin | 23.6 | 25.5 | 25.7 |
| `/api/hospital/patients` | Admin | 22.5 | 23.6 | 23.9 |
| `/api/patients/{patient_id}/progress` | Admin | 21.4 | 22.1 | 22.6 |
| `/api/discharge/readiness` | Admin | 13.8 | 17.5 | 19.5 |
| `/api/dashboard` | Admin | 15.1 | 16.0 | 17.9 |
| `/api/insights/overview` | Admin | 12.7 | 13.8 | 14.4 |
| `/api/insights/health` | Admin | 12.4 | 13.0 | 13.7 |
| `/api/revenue/claim-prep` | Admin | 11.9 | 12.8 | 13.8 |
| `/api/revenue/claim-prep/pack.html` | Admin | 11.0 | 11.6 | 12.0 |
| `/api/alerts` | Admin | 8.3 | 11.2 | 13.2 |
| `/api/revenue/leakage` | Admin | 9.9 | 11.0 | 12.1 |
| `/api/tasks` | Admin | 9.6 | 11.0 | 13.7 |
| `/api/audit` | Admin | 5.4 | 10.9 | 13.0 |
| `/api/patients/{patient_id}/timeline` | Admin | 9.8 | 10.7 | 11.1 |
| `/api/patients/{patient_id}` | Admin | 9.1 | 10.2 | 10.2 |
| `/api/medications/reconciliation` | Admin | 8.6 | 9.9 | 10.5 |
| `/api/patients/{patient_id}/state` | Admin | 9.1 | 9.9 | 10.4 |
| `/api/icu/flow-sheet` | Admin | 8.6 | 9.4 | 9.6 |
| `/api/referrals/form` | Senior | 8.5 | 9.4 | 51.4 |
| `/api/demo/status` | Admin | 7.2 | 9.3 | 44.5 |
| `/api/investigation-requests` | Admin | 8.5 | 9.3 | 12.6 |
| `/api/audit/{entity_id}` | Admin | 5.0 | 9.2 | 24.3 |
| `/api/discharge/reports` | Admin | 8.2 | 8.9 | 8.9 |
| `/api/referrals` | Admin | 8.1 | 8.9 | 9.5 |
| `/api/progress-notes` | Admin | 8.4 | 8.8 | 9.0 |
| `/api/medications` | Admin | 7.8 | 8.4 | 8.6 |
| `/api/notes/transcriptions` | Senior | 4.8 | 8.3 | 15.0 |
| `/api/investigations` | Admin | 7.8 | 8.2 | 8.3 |
| `/api/meta` | Admin | 7.6 | 8.0 | 8.0 |
| `/api/insights/performance` | Admin | 6.8 | 7.9 | 8.1 |
| `/api/insights/comparison` | Admin | 7.0 | 7.5 | 7.6 |
| `/api/patients/{patient_id}/consents` | Admin | 5.0 | 7.4 | 9.0 |
| `/api/insights/credits` | Admin | 6.5 | 7.1 | 7.4 |
| `/api/insights/records?kind=in_care` | Admin | 6.1 | 6.7 | 7.2 |
| `/api/insights/doctors` | Admin | 5.6 | 6.2 | 6.6 |
| `/api/insights/claims` | Admin | 5.4 | 5.9 | 6.3 |
| `/api/medications/administrations` | Admin | 4.8 | 5.6 | 5.8 |
| `/api/notes/latest` | Admin | 4.8 | 5.3 | 6.0 |
| `/api/events/{event_id}` | Admin | 4.4 | 4.9 | 5.0 |
| `/api/discharge/{draft_id}/print` | Senior | 4.1 | 4.5 | 11.4 |
| `/api/documents` | Admin | 3.8 | 4.4 | 4.5 |
| `/api/drafts/{draft_id}` | Senior | 3.9 | 4.4 | 4.5 |
| `/api/documents/{document_id}` | Admin | 3.7 | 4.2 | 4.9 |
| `/api/documents/{document_id}/file` | Admin | 3.5 | 4.1 | 4.4 |
| `/api/drafts` | Admin | 3.4 | 4.1 | 4.2 |
| `/api/document-requests` | Admin | 3.4 | 3.8 | 4.2 |
| `/api/documents/{document_id}/image` | Admin | 3.5 | 3.8 | 3.9 |
| `/api/alerts/quality` | Admin | 3.3 | 3.7 | 6.8 |
| `/api/credits` | Admin | 2.6 | 3.1 | 3.2 |
| `/api/modules` | Admin | 2.4 | 3.1 | 3.4 |
| `/api/patients` | Admin | 2.4 | 3.1 | 3.4 |
| `/api/integrations/status` | Admin | 2.5 | 3.0 | 3.8 |
| `/api/health` | Admin | 0.9 | 1.2 | 1.3 |
| `/api/users` | Admin | 0.9 | 1.2 | 1.3 |

Not measured (3 routes): `/api/intake/{intake_id}`, `/api/notes/transcribe/{audio_id}` and `/api/notes/transcriptions/{audio_id}`. They can poll the external transcription service, and there was no test job to look up. `/{full_path}` is the web-page fallback, not an API route.

`/api/drafts` was measured while the data held no drafts, so it is an empty-list time.

**pg_stat_statements (same window).** Enabled and working on the test server. 72 distinct statements, 19,694 calls, **363.5 ms total database time** for about 1,800 requests: about **11 SQL statements and 0.2 ms of database time per request**. The heaviest statement by total time is the `timeline_events` read (1,598 calls, mean 0.09 ms).

Top 5 statements by total time:

| Calls | Mean ms | Max ms | Total ms | Statement (start) |
| --- | --- | --- | --- | --- |
| 1598 | 0.09 | 0.23 | 142.8 | `SELECT timeline_events.id, timeline_events.patient_id, timeline_events…` |
| 2280 | 0.02 | 0.22 | 42.0 | `SELECT patients.id AS patients_id, patients.mrn AS patients_mrn, patie…` |
| 986 | 0.02 | 0.08 | 20.6 | `SELECT alerts.id, alerts.patient_id, alerts.encounter_id, alerts.rule_…` |
| 986 | 0.02 | 0.12 | 19.9 | `SELECT tasks.id, tasks.patient_id, tasks.encounter_id, tasks.title, ta…` |
| 986 | 0.02 | 0.25 | 19.1 | `SELECT documents.id, documents.patient_id, documents.encounter_id, doc…` |

**Slow-query log (200 ms).** Enabled. **0 statements** over 200 ms during the measurement window.

**What this means.** On this data, almost all of each request's time is spent in Python (building responses, Python-side filtering), not in PostgreSQL. The slowest routes are the dashboard and patient-list readers:

- `/api/hospital/dashboard`: about 24 ms
- `/api/hospital/patients`: about 23 ms
- `/api/patients/{id}/progress`: about 21 ms

This agrees with the source review (section 7.2, point 6). Whether they grow badly with more patients is not yet measured.

## 5. Database connection behaviour during LLM calls

**Result: yes. A database connection stays checked out, inside an open transaction, while the app waits for the AI model.** For discharge summaries, that transaction has already written, and it **holds a row lock on `credit_account`**. Proven at runtime.

**How it was traced.** A scratch script ran the real app in-process against the throwaway PostgreSQL. `LLM_MODE=live`, with the OpenAI client replaced by a fake, so nothing left the machine. At the moment the app called the model, the fake recorded the SQLAlchemy pool state and, from a second connection, `pg_stat_activity` plus a `SELECT … FROM credit_account FOR UPDATE NOWAIT` probe.

| Moment | Pool connections checked out | App backend state (`pg_stat_activity`) | Has written / holds transaction lock | `credit_account` row |
| --- | --- | --- | --- | --- |
| Idle, before the request | 0 | idle | no / no | — |
| **Inside the LLM call** (`POST /api/discharge/generate`, F9) | **1** | **idle in transaction** | **yes / yes** | **LOCKED** ("could not obtain lock on row in relation credit_account") |
| After the response | 0 | idle | no / no | — |
| Inside the transcription **upload** (`POST /api/intake/audio`) | 0 | idle | no / no | — |
| Inside the transcription **status poll** (`GET /api/intake/{id}`) | **1** | **idle in transaction** | no / no | — |

**Code path (evidence).**

- `backend/app/db.py:139-144`: `get_db()` opens one session per request and closes it only after the response. SQLAlchemy keeps a connection from the first query until commit, rollback or close.
- `backend/app/routes/discharge.py:44-55`: `credits.charge(...)` (line 48) runs **before** `generate_draft(...)` (line 50), with a single `db.commit()` at the end. The comment says this is deliberate ("a failed or refused generation rolls the charge back").
- `backend/app/services/credits.py:57-62`: the charge updates `account.balance`, which takes a row lock on the tenant's single `credit_account` row until commit.
- `backend/app/services/llm.py:132-138` and `:181`: the model call has `timeout=45`, and a repair call can follow with another 45 s, so the lock can be held for **up to about 90 s**.
- `backend/app/services/transcription.py:317-319`: the upload commits **before** `await upload_audio(...)`, so the connection is released (matches the trace). `:347`: the status poll awaits `get_job(...)` after loading the job, so the connection is held during the poll.
- **Same pattern, by code inspection only (not traced):**
    - `backend/app/routes/platform.py:211`: the intake document read charges credits, then calls `intake.extract(...)` (live model, `timeout=60`) in the same transaction.
    - `backend/app/routes/documents.py:122`: document upload charges credits in the request transaction.
    - Other `generate_draft` callers (ICU, investigations, notes, referrals, revenue) hold the connection during the call, but do not charge credits first in the route. F6 (medicines) always runs in cached mode, so it never waits on the model.

**Impact (reasoned, not load-tested):**

- With the default pool (5 + 10, 30 s wait), about 15 slow AI calls at once would exhaust the pool.
- Two AI requests that charge credits for the same hospital at the same time run one after another, because the second waits for the first's credit-row lock.

Changing this means choosing between "charge rolls back with a failed generation" (today's behaviour) and shorter transactions. That is a design decision for Phase 6, not made here.

## 6. File-byte transfer findings

**Result: files are sent to PostgreSQL in binary, but read back as hex text (double size).** Measured on the wire.

**How it was measured.** A byte-counting TCP relay ran between the app's own SQLAlchemy engine and the throwaway database. The app's `file_store` wrote, read and re-wrote a 2 MiB random file (key `phase0/wire-test.bin`, deleted afterwards). The bytes read back matched the original exactly.

| Step | File size | Bytes app → database | Bytes database → app | Ratio up / down |
| --- | --- | --- | --- | --- |
| Write new file (`file_store.put` + commit) | 2,097,152 | 2,098,150 | 393 | **1.0× / 0** |
| Read file (`file_store.get`) | 2,097,152 | 556 | 4,194,859 | 0 / **2.0×** |
| Re-save same key with new content (`file_store.put` on an existing row) | 2,097,152 | 2,098,021 | 4,194,892 | **1.0× / 2.0×** |

**Why:**

- **Upload:** psycopg 3.3.9 (binary implementation, libpq 18.0.4) adapts Python `bytes` with `BytesBinaryDumper` by default, so query parameters go out in binary.
- **Download:** the default (text-format) cursors that SQLAlchemy uses return `bytea` results in PostgreSQL's hex text form, which psycopg decodes. That doubles the size on the wire.
- **Re-save:** `file_store.put` first loads the existing row (`db.get(StoredFile, key)`), so re-saving reads the old file at 2× and then writes the new one at 1×.

For a 25 MB recording, that is about **50 MB to read** and about **75 MB to overwrite**.

This confirms the source review's concern for reads (section 7.2, point 5) and shows that writes are not doubled. No change was made to the file-storage code.

## 7. Pending decisions and approvals

The plan was approved by the team lead (reported by Nehanitha on 15 Dec 2026). No other decision has been answered, so none is assumed.

| # | Decision | Phase | Status |
| --- | --- | --- | --- |
| 1 | Approve the phased plan and its order | All | **Approved** |
| **2** | **Base branch: merge #15 and #16 into `database` before Phase 1, or name another base** | 0 → 1 | **Pending: blocks Phase 1** |
| 3 | PostgreSQL test environment (Docker was asked for; the local install was used, see section 2) | 0 | **Pending: please confirm the local install is acceptable, or require Docker** |
| 4 | Keep the `pat_ravi` patient fallback or require an explicit patient | 1 | Pending: blocks Phase 1 task 3 |
| 5 | Which upload file types are allowed | 1 | Pending: blocks Phase 1 task 6 |
| 6 | `approved_by` in the signing request: ignore or remove | 1 | Pending: blocks Phase 1 task 7 |
| 7 | Sign-in method and identity provider | 2 | Pending |
| 8 | Session storage; `users` / sessions table changes | 2 | Pending |
| 9 | How tests act as a user after sign-in | 2 | Pending |
| 10 | Step-up method at signing | 2 | Pending |
| 11 | Integration credential | 2 | Pending |
| 12 | 404 or 403; any stricter patient-access rule | 3 | Pending |
| 13 | Database role names and owner; `verify-full` and certificates | 4 | Pending |
| 14 | Audit columns; production tenant flag; demo reset behaviour | 5 | Pending |
| 15 | Anchor storage for the audit hash chain | 5 | Pending |
| 16 | Audit reads of patient records | 5 | Pending |
| 17 | Owner of the legal review (DPDP, ABDM, HIPAA) | 5 | Pending |
| 18 | PgBouncer, pool sizes, index migration (Phase 0 numbers now available) | 6 | Pending |
| 19 | Object store, key service, migration window | 7 | Pending |
| 20 | Projector: build (A) or remove the fact schema (B) | 8 | Pending |
| 21 | `xid8` and `varchar[]` type changes | 9 | Pending |
| 22 | Run Phase 10 at all; platform choice | 10 | Pending |

**Base branch (decision #2).**

- **Today:** `database` is at `fc117a5` and does not contain #15 or #16. This laptop's `feat/admin-tabs` contains both, and Phase 0 ran on it.
- **Option A, merge both PRs first (the plan's suggestion):** Phase 1 then starts from one shared base, and each phase PR targets `database` cleanly.
- **Option B, branch Phase 1 from `feat/admin-tabs`:** Phase 1 then stacks on top of #16 until #16 is merged.

**New question for the lead from Phase 0's findings.** Should Phase 6 address the AI-call transaction (section 5) and the hex reads of files (section 6)? Both were found here and are not yet tasks in the plan.

## 8. Blockers and tasks not completed

| Item | Status | What is needed |
| --- | --- | --- |
| Phase 0 task 1, agree the base branch | **Not done**: a lead decision | Decision #2 |
| Phase 0 task 2, Docker container | **Not done as written**: Docker engine not running. Replaced by the local PostgreSQL 18.7 install in a throwaway folder. | Lead confirms (decision #3), or Docker Desktop is started and the PostgreSQL steps are re-run in a container |
| Latency for 3 transcription and intake routes | Not measured | A test transcription job; they would poll the external service |
| Latency for POST/PUT routes (AI generation, signing, uploads) | Not measured | Approval to measure write routes on throwaway data |
| Latency at realistic data volume | Not measured (demo data has 1 patient) | Approval for a larger, copied or generated test data set |
| Document upload and intake-document paths under a live model | Code inspection only, not runtime-traced | Optional: same trace as section 5 |
| Phase 0 task 7, decisions | Only #1 answered | Lead answers, at least #2–#6 before Phase 1 |

Nothing failed that was expected to pass. The one failure seen (the UTF-8 encoding error, section 3) was caused by the Windows text encoding, and passed when re-run with UTF-8.

## 9. Exact commands used

Paths: the repo is `<repo>`. `$S` is the session scratch folder `<scratch>`. `$P` is `C:\Program Files\PostgreSQL\18\bin`.

```bash
# 1. Baseline (read-only)
git rev-parse --show-toplevel; git branch --show-current; git rev-parse HEAD
git status --short --branch; git status --porcelain --untracked-files=all; git stash list
git remote -v; git log --oneline -12
git merge-base --is-ancestor f219ea9 HEAD          # PR #15 head in this branch -> yes
git rev-parse origin/feat/admin-tabs origin/feat/role-permissions origin/database
curl -s "https://api.github.com/repos/medibytesinternational-netizen/simple-demo/pulls?state=all&per_page=5"   # #15, #16 open, not merged

# 2. Environment checks
docker --version; docker info; docker context ls; wsl -l -v
"$P/postgres.exe" --version; sc query state= all | grep -A3 postgresql; netstat -ano | grep :5432

# 2. Throwaway PostgreSQL 18 (scratch folder, 127.0.0.1:55432 only, trust auth, test data only)
"$P/initdb.exe" -D "$S/pgdata" -U postgres --auth=trust --encoding=UTF8 --no-locale
# appended to $S/pgdata/postgresql.conf:
#   listen_addresses='127.0.0.1'  port=55432  shared_preload_libraries='pg_stat_statements'
#   pg_stat_statements.track=all  log_min_duration_statement=200  logging_collector=on
"$P/pg_ctl.exe" -D "$S/pgdata" -l "$S/pg_ctl.log" -w start
createdb -h 127.0.0.1 -p 55432 -U postgres medibytes   # also clinical_app, clinical_seed, clinical_coverage,
                                                       # clinical_migrations, phase0_trace, phase0_perf

# 3. Tests (run in backend/)
python -m pytest -q -rs -p no:cacheprovider                                        # SQLite
TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/medibytes TEST_CLINICAL_SCHEMA=0 \
  MEDIBYTES_CAPTURE_DIR="$S/capture" PYTHONPATH=../docs/postgresql/clinical-db/tools \
  python -m pytest -q -rs -p no:cacheprovider -p capture_plugin                    # PostgreSQL 18
TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/clinical_app TEST_CLINICAL_SCHEMA=1 \
  python -m pytest -q -rs -p no:cacheprovider tests/test_auto_commit_labs.py tests/test_clinical_db_review.py \
  tests/test_patient_registration.py tests/test_single_doctor.py                   # clinical smoke
TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/clinical_app TEST_CLINICAL_SCHEMA=1 \
  python -m pytest -v -rs -p no:cacheprovider <the 8 test ids in section 3>        # the 8 tests

# 3. Schema checks (backend/; PATH includes $P; PGHOST=127.0.0.1 PGPORT=55432 PGUSER=postgres; PYTHONUTF8=1)
python ../docs/postgresql/clinical-db/tools/oracle.py "$S/seed"
python ../docs/postgresql/clinical-db/tools/project.py "$S/seed/rows.json" > "$S/seed/load.sql"
psql -v ON_ERROR_STOP=1 -d clinical_seed -f ../docs/postgresql/clinical-db/schema.sql \
  -f ../docs/postgresql/clinical-db/queries.sql -f "$S/seed/load.sql" -f ../docs/postgresql/clinical-db/verify.sql
python ../docs/postgresql/clinical-db/tools/project.py --capture "$S/capture/final.json" > "$S/cov/load.sql"
psql -v ON_ERROR_STOP=1 -d clinical_coverage -f ../docs/postgresql/clinical-db/schema.sql -f ../docs/postgresql/clinical-db/queries.sql
psql -v ON_ERROR_STOP=1 -d clinical_coverage -f "$S/cov/load.sql"
psql -v ON_ERROR_STOP=1 -v tests=979 -d clinical_coverage -f ../docs/postgresql/clinical-db/coverage.sql
python ../docs/postgresql/clinical-db/tools/coverage.py .
DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/clinical_migrations \
  sh -c 'alembic upgrade head && alembic downgrade base && alembic upgrade head'

# 3. Frontend (frontend/)
npx tsc --noEmit -p .
npx vite build --outDir "$S/vite_dist" --emptyOutDir

# 4. Latency (throwaway backend on 127.0.0.1:8020, then the measuring script)
DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/phase0_perf UPLOADS_DIR="$S/perf_uploads" \
  LLM_MODE=cached OPENAI_API_KEY= HF_TOKEN= MEDIBYTES_API_KEY= MEDIBYTES_BACKGROUND=0 MEDIBYTES_CLOCK=demo \
  CLINICAL_PG_SCHEMA=0 python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
python -I "$S/measure_routes.py" "$S/perf_results.json" "$S/pgdata/log/postgresql.log"
# plus an inline script: POST /api/discharge/generate (cached) on phase0_perf, then 3+30 GETs of
# /api/drafts/{id}, /api/discharge/{id}/print, /api/insights/records?kind=in_care  -> $S/perf_extra.json

# 5. Connection during LLM calls
python -I "$S/trace_llm_session.py" "<repo>/backend" postgresql+psycopg://postgres@127.0.0.1:55432/phase0_trace

# 6. File bytes on the wire
python -I "$S/trace_bytea_wire.py" "<repo>/backend"

# Clean-up
"$P/pg_ctl.exe" -D "$S/pgdata" -m fast -w stop      # throwaway server stopped; test backend on 8020 stopped
git status --short                                   # still clean
```

The scratch scripts and raw outputs are in `$S`:

- Scripts: `trace_llm_session.py`, `trace_bytea_wire.py`, `measure_routes.py`
- Test and check output: `t1_sqlite.txt` … `t7_build.txt`
- Measurement and trace output: `perf_results.json`, `perf_extra.json`, `trace_output.txt`, `wire_output.txt`

This scratch folder is temporary and can be cleared by a reboot. Copy it if the lead wants the raw files kept.

## 10. Confirmation of what was not changed

- **Application code, configuration, migrations, schemas:** not modified. `git status` was clean before and after Phase 0. No file in the repository was created, edited or deleted. The frontend build was written to the scratch folder, not `frontend/dist`.
- **Git:** no branch created or switched, no merge, commit, push, stash, reset or history change.
- **Databases:** no connection to any real database. The existing PostgreSQL service on port 5432 was not connected to and was left running. All work used throwaway databases on a separate test server (`127.0.0.1:55432`), which is now stopped.
- **Production:** nothing connected to or changed.
- **External services:** none called. The AI model and transcription service were replaced by local fakes in the traces, and the latency run used cached mode with empty keys.
- **Permissions:** no role or permission changed.
- **Phase 1:** not started.

## Request

Please review this report, then:

1. Confirm the PostgreSQL test environment (decision #3).
2. Decide the base branch (decision #2).
3. Answer the Phase 1 decisions (#4, #5, #6).
4. Approve the start of **Phase 1: Fail closed and critical quick fixes**.
