# MediBytes Clinical Database: implementation plan

## Context

`docs/postgresql/MediBytes-Clinical-Database-Design.md` (on `main`) is a reviewed design: 39 PostgreSQL tables, structured facts projected from the event record, discharge and contradiction checks as SQL views. **Nothing is implemented.** The app runs on SQLite, has no migration framework (`db.py` `_ensure_sqlite_columns`), no CI (`.github/` is absent), and about 118 read sites in `backend/app` query events directly (`timeline.list_events`, `get_state`, `claims.py`, `rules.py`, F9, `discharge_form.py`, `routes/hospital.py`).

The design's section 12 sets the order: M0 PostgreSQL, M1 shadow-write, M2 switch readers, M3 remove old paths, M4 partition. This plan expands each step into work that can be built, tested and rolled back. It assumes the design is approved. **Gate: the team lead settles decisions C1–C13 first**, because C1 (findings vs alerts), C2 (extraction of free-text holds), C3 (one DB vs per-hospital) and C13 (users table) change what gets built.

Principles: SQLite stays the system of record until M2 is proven; every step is behind a flag and can be undone; the old Python readers stay as the oracle until the new one agrees with them on real data; `backend/medibytes.db` is never modified (migrate a copy).

## Phase 0: groundwork (about 1 week)

1. **CI.** Add `.github/workflows/ci.yml`: backend pytest, frontend `tsc -b` and build, and a `postgres:18` service container that runs `verify.sql` and `coverage.sql`. Nothing else can merge safely without this.
2. **Dependencies.** Add `psycopg[binary]`, `alembic` to `requirements.txt`. Add `database_url` handling for `postgresql+psycopg://` in `config.py`.
3. **Dual-database test run.** Parametrise the pytest `conftest` temp DB over SQLite and PostgreSQL (container). The 753 tests must pass on both before M1 starts. This is the main guard against drift.
4. **Settle C1–C13** and record the answers in the design doc.

Exit: CI green on `main`; the suite runs on both databases.

## Phase 1: M0, PostgreSQL under one tenant (about 2 weeks)

**Build**
- `backend/alembic/` with revision 0001 = `docs/postgresql/clinical-db/schema.sql` split into ordered revisions: extensions and tenants; core record (patients, encounters, `timeline_events`, write-once trigger); notes and claims; the 8 fact tables; findings and rules; workflow and platform tables; row-level security; views (`queries.sql`) as a separate repeatable revision. Alembic replaces `_ensure_sqlite_columns` for PostgreSQL only.
- `models.py` / `models_ext/`: add `tenant_id` to every model, composite keys and FKs, `Numeric(12,2)` for money, `JSONB`, `timestamptz`. Keep SQLite-compatible types through SQLAlchemy variants so both databases work during the transition.
- `db.py`: engine for PostgreSQL; `get_db()` runs `SET LOCAL app.tenant_id` per request; a tenant resolver (one tenant, `demo_hospital`, from config until C3 is decided). Pool sizing and `pool_pre_ping`.
- `tools/migrate_sqlite.py` (new, from `tools/project.py` helpers): copies a **copy** of the SQLite file into PostgreSQL in FK order inside one transaction. Steps: orphan report first (rows whose patient, visit or event is missing: report, never guess), relative paths (strip up to `/uploads/`), intake `meta.json` → `intake_captures`, users list → `users`, `intake:<id>` patient ids → `transcription_jobs.intake_id`, `patients.allergies`/`problems` → `patient_lists_import` events (`evt_mig_lists_<pid>`).
- Reconciliation report: per-table row counts, sums of money columns, SHA-256 of every file path's file, and event-chain integrity (supersede chain, `created_xact`).

**Test**
- Migrate the seed DB and the test-suite captures; `verify.sql` 32/32 and `coverage.sql` 15/15 must still pass in CI.
- Run the migration twice: the second run on a non-empty target must refuse, not duplicate.
- Kill the migration mid-way (fault injection): the transaction rolls back and the target is empty.
- Orphan fixtures (the 3 known test rows) must be reported with their ids.

Exit: the app runs on PostgreSQL with no behaviour change; all 753 tests pass on PostgreSQL.

## Phase 2: M1, shadow-write the facts (about 3 weeks)

**Build**
- `services/facts/` package: `registry.py` (from `tools/project.py` REGISTRY, NOTE_TYPES, RECORD_ONLY), `handlers/` one module per fact kind, `claims.py` (the generic claim walker with `SKIP_KEYS` / `TEXT_KEYS`), `ids.py` (the stable sha1 ids), `rebuild.py`.
- SQLAlchemy `after_flush` hook, registered in `db.py`, that projects each new `TimelineEvent` in the same transaction. It is covered by the two creators, `timeline.add_event()` and `seed._event()`. Behind `FACTS_SHADOW=on`; a projector error is logged and counted but **must not fail the user's request** in shadow mode.
- Make the projector a hard failure in tests and CI (unknown type stops it) so a new event type cannot ship unmapped; run `tools/coverage.py` in CI.
- `rebuild` CLI: `python -m app.services.facts.rebuild --patient X | --all`, replays in `occurred_at` order, deletes facts first, idempotent, batched (1,000 patients per transaction), resumable.
- `fact_review` and `result_review` event types so a person's decision survives a rebuild; `routes/labs.py` writes them.
- Backfill: run `rebuild --all` on the migrated data.
- `findings` writer: SQL rules (`rule_results`) → `findings` with fingerprints and statuses; the nightly job.

**Test**
- Unit: each handler against fixtures including the edge cases in the design: "Penicillin – rash" split, negated allergy with no substance, empty payload (counted, not guessed), superseded events, mixed units, reference-range parsing, duplicate allergy mentions (`current_allergies` DISTINCT ON).
- Property test: rebuild twice gives identical fact ids; rebuild after a `fact_review` keeps the refuted state.
- Comparison job (nightly and in CI on the seed): `rule_results` vs `rules.py` alerts and `claim_prep()` contradictions; discharge views vs `f09`; `current_*` vs `get_state()`. Expected differences are written down (pending now includes open requests; R2 cites the allergy record too). Any other difference fails the job.
- Concurrency: two sessions approving the same note; a rebuild running while a new event arrives (the hook and the rebuild must not duplicate facts: unique stable ids plus `ON CONFLICT DO NOTHING`).

Exit: shadow facts agree with the old code on the seed, the test captures and the migrated real copy for 2 weeks of nightly runs.

## Phase 3: M2, switch readers one at a time (about 4 weeks)

Order, lowest risk first. Each switch: flag `READ_<NAME>=sql`, the old function kept and run alongside in "compare" mode (log differences), flip when 2 weeks agree, delete the old code in M3.

1. `routes/hospital.py` dashboard (4 scans plus N+1 → views).
2. `timeline.get_state()` → `current_*` views.
3. F9 `cached/f09_discharge.py` and `discharge_form.py` → discharge views (fixes the 120-event cut and the cross-visit leak at `discharge_form.py:139`).
4. Contradictions (`claims.py`, `rules.py`) → `findings`.
5. `list_events` filtering by type/status → indexed SQL; keep the API shape.
6. Frontend: only where the API shape changes (the `open_requests` list in discharge pending); `tsc` and a Playwright check of F9, F12, F13.

**Test:** the compare-mode diff log is the test; plus the existing 753 tests on PostgreSQL with each flag on; API contract check (`contract_check.py`) unchanged.

## Phase 4: M3, remove old paths (about 1 week)

- Remove `patients.allergies` / `problems` columns, serving a compatibility view meanwhile.
- Remove the Python phrase matchers **only after** C2's extraction step is live and has run on real notes; until then keep them.
- Delete `_ensure_sqlite_columns` for PostgreSQL, the old readers, and the flags.

## Phase 5: M4, scale for more hospitals (only when a second hospital arrives)

Hash-partition `timeline_events`, `note_claims`, fact tables and `audit_entries` on `tenant_id`; range-partition `observation_facts` by month; PgBouncer (transaction mode, `SET LOCAL` is safe); a read replica for dashboards; a GIN index on `payload` only if a measured query needs it. Re-run the scale check after each.

## Cross-cutting

**Security**
- Row-level security forced on all 34 tables; the app connects as a **non-owner role** (the owner bypasses RLS). Separate roles: `app_rw`, `migrator` (DDL), `reporting_ro`. Test that the app role cannot `ALTER`, `DROP`, or disable RLS.
- Per-request tenant set with `SET LOCAL`; a request with no tenant sees nothing; a CI test enumerates every table with `tenant_id` and proves cross-tenant reads return 0 rows.
- Write-once events and append-only audit enforced by triggers; test `UPDATE`/`DELETE` are refused in production tenants.
- Secrets from environment, TLS to the database, least-privilege grants, no PHI in logs (the projector logs event ids, never payload text). Backups encrypted; audit of who read what stays in `audit_entries`.
- File paths: relative CHECK plus the containment check in the code, both tested with `..` and absolute paths.

**Performance and scale**
- Targets from section 14.2 become CI/perf gates: per-patient queries under 100 ms at 20,000 patients (760k events, 1M facts). Re-run `scale_check.sql` per release and on every new index or view.
- `EXPLAIN (ANALYZE, BUFFERS)` review for each view; reject any plan with a seq scan on a table over 100k rows for a per-patient query.
- Autovacuum tuning on `timeline_events` and fact tables; `pg_stat_statements` on; slow-query log at 200 ms.
- Rebuild and backfill are batched and throttled so they do not starve the live app.

**Edge cases to cover explicitly (each gets a named test)**
- Event with no typed field; unknown event type; superseded chain of 3+; supersede arriving after the fact was read.
- Same allergy in registration, note and draft (one current row); "no known allergies" vs a later allergy.
- Hold/stop written as text only (until C2) vs structured `plan_actions`.
- Encounter-less notes (`encounter_id` null); intake audio before registration (no patient yet); consent withdrawn.
- Money rounding (`numeric`), negative variances, bills with lines above and below price.
- Timezones (store `timestamptz`, display in tenant zone); clock changes via `clock.now()` in tests.
- Demo reset (`seed._clear` order) under deferred FKs; reset must be refused in a production tenant.
- Orphans in SQLite that PostgreSQL refuses: counted before M0, never silently dropped.
- Two requests editing the same draft; MRN allocation race (savepoint and bounded retry).

**Operations**
- Alembic downgrade tested for each revision; point-in-time recovery drilled once before M2; a runbook for rebuild, rollback to SQLite (flags off), and restore.
- Rollback rule: until M3, turning the flags off returns every reader to today's code, and SQLite remains the system of record.
- Monitoring: projector error count, shadow-vs-old diff count, replication lag, connection pool saturation, table and index bloat.

## Critical files

- New: `backend/alembic/**`, `backend/app/services/facts/**`, `backend/tools/migrate_sqlite.py`, `.github/workflows/ci.yml`.
- Reuse as-is or port: `docs/postgresql/clinical-db/schema.sql`, `queries.sql`, `verify.sql`, `coverage.sql`, `scale_check.sql`; `tools/project.py` (the reference projector), `coverage.py`, `oracle.py`, `capture_plugin.py`.
- Modify: `backend/app/db.py`, `models.py`, `models_ext/*`, `services/timeline.py` (`add_event`, `get_state`, `list_events`), `seed.py` (`_event`, `_clear`), `services/intake.py`, `services/identity.py`, `routes/platform.py`, `routes/labs.py`, `claims.py`, `rules.py`, `cached/f09_discharge.py`, `discharge_form.py`, `routes/hospital.py`.

## Verification (end to end)

1. CI: 753 backend tests on SQLite and PostgreSQL, frontend `tsc` and build, `verify.sql` 32/32, `coverage.sql` 15/15, `coverage.py` 35/35.
2. Migration rehearsal on a copy of the real database: orphan report, reconciliation report, byte-identical files.
3. Shadow period: nightly compare job with zero unexplained differences for 2 weeks.
4. Scale: `scale_check.sql` with 20,000 patients; every per-patient query under 100 ms.
5. Security: the cross-tenant test, role-privilege test, trigger tests, and a path-traversal test.
6. Manual: Playwright pass through registration → F1 → F2 → F4 → F6 → F9 → F12 → F13 on PostgreSQL, comparing screens with the SQLite run.

## Open items needing your decision before Phase 1

- C1–C13 answers (especially C1, C2, C3, C13).
- Who owns the production PostgreSQL (managed service or self-hosted) and the backup/PITR requirement.
- Real data access for the rehearsal: without it, the "real data" checks in Phases 1 and 2 stay unverified.
