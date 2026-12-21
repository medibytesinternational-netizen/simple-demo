# MediBytes database: improvement plan, implementation steps and verification

**Who this is for:** the intern who will implement it. You know Python and basic SQL. You do not need to know MongoDB or AWS to start.
**Status:** proposal, not yet approved. Items marked **DECISION** need the project lead before you start them.
**Evidence:** every "why" below comes from `research/technical-medibytes-database-2026-12-14.md` (read sections 2, 4, 5 and 7 first). Commands in this file were **not run** by the author. Phase 0 starts by running them, and you should fix this file where a command is wrong.

---

## 1. The problem in five lines

1. Nobody is logged in. Identity is the `X-User-Id` header, and no header means Admin (`backend/app/services/identity.py`, `set_context`).
2. The database's protections are weaker than they look: the audit table only refuses changes for tenants marked `production`, but the app always creates its tenant as `demo` (`backend/app/db.py`, `init_db`), and `POST /api/demo/reset` has no guard and deletes audit rows.
3. 40 tables and 16 views exist, but 8 fact tables and all 16 views have no reader in the app, and no latency has ever been measured on the paths the app really uses.
4. Files live in the database as `bytea`, and `file_store.put` loads a whole existing file before overwriting it.
5. About 185 query call sites in routes and services talk to SQLAlchemy directly, so changing databases means touching all of them.

## 2. The solution in one page

> **Where the detail is:** authentication and authorization are designed and broken into tasks in **Part B** (after section 9). The portable data architecture (rules, layers, aggregate map, migration strategy) is in **Part C**. The phases in section 5 give the order of work; where they differ from Parts B and C, the parts win.

**Stay on PostgreSQL as the system of record, and make the code portable behind small interfaces ("ports").** Do not rewrite for MongoDB now. The reasons: this data is heavily relational (composite foreign keys, row-level security, triggers), the FHIR servers the research found (Medplum, Aidbox, HAPI) are PostgreSQL-based, and MongoDB would need every one of those guarantees rebuilt in code. What we build instead makes a later move to MongoDB, or to AWS, a swap of adapters, and proves it with a test.

| # | Change | What it buys |
|---|---|---|
| S1 | Fail-closed identity, then real sign-in; user and tenant come from the session | Security |
| S2 | `app.user_id` passed into the database next to `app.tenant_id` | Attributable audit rows and policies |
| S3 | Two database roles: `migrator` (owns tables) and `app_rw` (no superuser, no owner, no BYPASSRLS) | Row-level security actually binds |
| S4 | Audit rows carry user id, request id, IP and a hash chain; protection no longer depends on the tenant being `production` | Tamper evidence |
| S5 | `FileStore` interface with a database adapter and an S3 adapter; the database keeps key, size and SHA-256 | Smaller backups, AWS-ready |
| S6 | Four repository ports: `EventStore`, `WorkStore`, `FileStore`, `AuditLog`, with SQLAlchemy adapters | Portability |
| S7 | Invariants (write-once events, approval gates, patient match) enforced in services first; triggers stay as a second line | Same behaviour on any database |
| S8 | Measure first: route timing, query counts, `pg_stat_statements`; then fix `file_store.put`, the dashboard, the pool | Latency |
| S9 | NDJSON export and import with checksums; contract tests run against every adapter | Proof the data can move |

**AWS mapping (when needed):** RDS or Aurora *PostgreSQL* (same engine, so RLS, triggers and views keep working), S3 for files with server-side encryption, Secrets Manager for credentials. One source in the research (a competitor's page, low reliability) says Aurora DSQL lacks foreign keys and triggers, so avoid DSQL for this schema.

**MongoDB mapping (spike only, Phase 7):** one `events` collection (immutable documents, `tenant_id` plus `id` unique index), `drafts` with embedded `content`, one collection per workflow type referencing `patient_id`, files in object storage. Derived fact tables are not migrated; they are rebuilt from events.

## 3. Decisions the lead must make first

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Build the fact projector (milestone M1 in the older plan) or leave `0003` and the views unused? | Leave unused for now. Build the dashboard on indexed SQL over the base tables (Phase 8). Revisit when a reader needs facts. |
| D2 | Sign-in method: hospital OIDC provider, or local passwords (Argon2id) first? | Local passwords behind a server session first (the `users.password_hash` column exists); keep the identity code behind one function so OIDC can replace it. |
| D3 | Where does production PostgreSQL run (managed or self-hosted)? Is point-in-time recovery required? | Needed before Phase 2 and Phase 5. |
| D4 | May we add dependencies `boto3` (S3) and, for the spike, `pymongo`? | Yes, in a separate pull request, only when Phase 5 or 7 starts. |
| D5 | Does HIPAA, India's DPDP Rules, or both apply to the first customer? | Ask legal. The research found the DPDP rules phase in around 13 May 2027 and HIPAA encryption stays "addressable" for now; not legal advice. |
| D6 | Patient scope: may every doctor open every patient, or only staff on the patient's care team? Does the nurse role see only assigned patients? | Admin and senior doctor see all patients in the tenant; junior doctor and nurse see only patients on their care team or under an active break-glass grant. Roll out in `audit` mode first (Part B, B5). |
| D7 | Session lifetime, password length rule, and whether MFA is required for doctors | Idle 30 minutes and absolute 12 hours as defaults to start from (our choice, not a standard); MFA (TOTP) for doctors in a later step; take the length rule from OWASP ASVS chapter V6 after reading it (the research did not verify the number). |

## 4. Rules for every task

- One task, one pull request, one branch off `main`. Keep it under about 400 changed lines.
- Run the full test suite before you push (section 7, V3). No task is done with a red test.
- New behaviour gets a test. A bug fix gets a test that fails before the fix.
- Never edit an existing Alembic revision. Add a new one (`backend/alembic/versions/0009_*.py` with its SQL in `backend/alembic/sql/0009_*.sql`, same pattern as `0008`). Every revision needs a working `downgrade`.
- No PHI in logs, tests, screenshots or pull requests. Use the seeded demo patient only.
- If a step is unclear, ask. Do not guess on anything in section 3.

---

## 5. Implementation plan

Order matters. Phases 0 to 2 are safe and small. Phase 3 depends on D2. Phase 4 is the big refactor and can run in parallel with Phase 5 once Phase 2 is merged.

### Phase 0: baseline (1–2 days)

Goal: know what works and how fast it is today, before changing anything.

0.1 **Run the existing checks locally** following section 7, V1 to V4. Write the results in `docs/postgresql/baseline.md`: Python and PostgreSQL versions, pass/fail, and any command in this file that needed a fix.
0.2 **Run the full suite on the clinical schema once.** CI runs the full suite with `TEST_CLINICAL_SCHEMA=0` and only four test files with `TEST_CLINICAL_SCHEMA=1` (`.github/workflows/ci.yml`). Try `TEST_CLINICAL_SCHEMA=1` for everything and list the failures in `baseline.md`. Do not fix them yet.
0.3 **Add a request timing log.** In `backend/app/main.py` add a middleware that logs method, route template, status, total milliseconds and the number of SQL statements. Count statements with a SQLAlchemy `before_cursor_execute` event on the engine in `backend/app/db.py`, stored in a `ContextVar`. Log route templates (`/drafts/{id}`), never raw URLs or query strings.
   *Done when:* every request logs one line, and a test checks the count increments.
0.4 **Record route latency.** Start the app on PostgreSQL, run the frontend or a script through the main features (register patient, F1 consult, F2, F4, F9, F12, F14 dashboard, F16 timeline, a document upload), and write p50 and the worst time per route into `baseline.md`. This is the number all later work is compared with.
0.5 **Run the scale check** (V10) and record the timings next to the repo's published ones (`MediBytes-Clinical-Database-Design.md`, section 14.2).

*Phase 0 done when:* `baseline.md` exists and lists latency for at least the ten busiest routes.

### Phase 1: quick safety and speed fixes (2–3 days)

1.1 **`file_store.put` without reading the file** (`backend/app/services/file_store.py`). It calls `db.get(StoredFile, key)`, which loads `content`. Replace with one `INSERT ... ON CONFLICT (tenant_id, key) DO UPDATE` through SQLAlchemy's PostgreSQL `insert().on_conflict_do_update()`, keep the SQLite path as it is, and keep the key validation. Test: `backend/tests/test_file_store.py` still passes, plus a test that saving the same key twice leaves one row with the new SHA-256.
1.2 **Make the tenant environment configurable and enforce it.** Add `TENANT_ENVIRONMENT` (`demo` default, `production` allowed) to `backend/app/config.py`; use it in the `INSERT INTO tenants` in `db.init_db`, with `ON CONFLICT (id) DO UPDATE SET environment = EXCLUDED.environment`. Make `reset_demo` (`backend/app/seed.py`) raise when the environment is `production`. Test both.
1.3 **Guard the dangerous routes.** `POST /demo/reset` (`backend/app/routes/hospital.py`): add a `demo_reset` permission to `PERMISSIONS` in `identity.py` (Admin only) and use `require("demo_reset")`; refuse in production (1.2). Do the same permission check for `POST /progress-notes/report` and the audit list routes (see `docs/security/Security-Assessment.md`, section 4).
1.4 **Fail closed, behind a flag.** Add `REQUIRE_IDENTITY` (default off so the demo and tests keep working). When on, a request without a valid `X-User-Id` gets 401 instead of the Admin default (`identity.set_context` and `main.identity_middleware`). Test with the flag on. This is a stepping stone; it is not real authentication.
1.5 **One round trip, not two, per transaction.** In `db._set_local_tenant`, keep a single statement and give it both values, ready for Phase 3: `SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)`. For now `:u` is the acting user id or an empty string.
1.6 **Upload content types.** In `backend/app/routes/documents.py` serve only an allowlist (PDF, PNG, JPEG, plain text), set `X-Content-Type-Options: nosniff` and `Content-Disposition`. Test that an uploaded `text/html` is served as a download, not rendered.

*Phase 1 done when:* all tests pass on SQLite and PostgreSQL, and re-running Phase 0.4 shows no route got slower.

### Phase 2: database roles and proof that row-level security works (2–3 days; needs D3)

Why: row security is bypassed by superusers, `BYPASSRLS` roles and table owners unless `FORCE` is set, and CI connects as the `postgres` superuser, so today's tests cannot prove isolation.

2.1 **Create two roles** in a new revision `0009_roles`:
   - `medibytes_migrator`: owns the tables, runs Alembic.
   - `medibytes_app`: `LOGIN NOSUPERUSER NOBYPASSRLS`, with `SELECT, INSERT, UPDATE, DELETE` on tables and `USAGE` on sequences, and **no** `CREATE`, no `TRIGGER`, no `TRUNCATE`. For `audit_entries` grant only `SELECT, INSERT`.
   Passwords come from the environment, never from the repository.
2. **Use two URLs.** `DATABASE_URL` is the app role; add `MIGRATION_DATABASE_URL` for Alembic (`backend/alembic/env.py`, `backend/app/db_migrations.py`). If the second is unset, fall back to `DATABASE_URL` so local setups keep working.
3. **Startup lock.** `init_db` uses `pg_advisory_lock` on a dedicated connection. That is fine on a direct connection. Add a comment and a README line: migrations must use a direct connection, not a transaction-mode pooler.
4. **Add the isolation test** (`backend/tests/test_rls_isolation.py`, PostgreSQL only, skipped on SQLite). It connects as `medibytes_app`, inserts a second tenant's patient through the migrator connection, then asserts the app connection sees zero of that tenant's rows with the wrong tenant set and with none set. Enumerate every table that has a `tenant_id` column from `information_schema` and test each one.
5. **Add `sslmode`.** Document `?sslmode=verify-full&sslrootcert=...` for production in `backend/.env.example`. The PostgreSQL docs say the default `prefer` gives no protection against impersonation.
6. **CI.** Add a job step that creates the two roles and runs the new test. CI must stop relying on the superuser for this test.

*Phase 2 done when:* the isolation test passes as `medibytes_app`, and a test proves `medibytes_app` cannot `ALTER TABLE`, `DROP TABLE`, `TRUNCATE` or `UPDATE audit_entries`.

### Phase 3: real identity and a trustworthy audit trail (1–2 weeks; needs D2)

> **Detail moved.** Tasks 3.1 to 3.7 and 3.11 are replaced by the full design in **Part B** (sessions, credentials, care-team scope, break-glass, route inventory test). Tasks 3.8 to 3.10 (audit chain) still apply as written. Where this phase and Part B differ, Part B wins.

3.1 **One identity function.** Move "who is acting" behind `current_identity()` in `identity.py`, returning user id, role and tenant. The middleware fills it from the session cookie. Nothing else reads headers.
3.2 **Sessions.** Add a `sessions` table (id hash, user id, created, expires, revoked, idle timeout) in a new revision. Cookie flags `HttpOnly`, `Secure`, `SameSite=Lax`. Add `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`. Passwords use Argon2id, for example m=19456 KiB, t=2, p=1, from the OWASP Password Storage Cheat Sheet; benchmark it on the server and tune. New dependency `argon2-cffi` needs D4-style approval.
3.3 **Tenant and user from the session**, and into the database through the single `set_config` from 1.5. Read them in SQL as `NULLIF(current_setting('app.user_id', true), '')`.
3.4 **Brute-force and lockout.** Count failures per account and per IP; slow responses after five; never say which of username or password was wrong.
3.5 **Frontend.** Replace the "Sign in as" dropdown in `frontend/src/components/Chrome.tsx` (the `Sign in as` select; `Shell.tsx` calls `session.setUser`, and `frontend/src/api.ts` sends `X-User-Id` from `localStorage`) with a login page; stop storing identity in `localStorage`; send cookies with `credentials: "include"`; remove `X-User-Id`. Keep the dropdown only when `REQUIRE_IDENTITY` is off (demo mode).
3.6 **System actor.** Replace the fixed `X-System-Id: sys_hms` with a shared secret (header `Authorization: Bearer`) compared in constant time, loaded from the environment.
3.7 **Signer from the identity.** In `routes/drafts.py` use `acting_name()` and the user id instead of `body.approved_by`; remove the client `actor` in accept-tasks. Optional but recommended: ask for the password or a PIN again when approving a note.
3.8 **Audit upgrade** (revision `0010_audit_chain`): add `actor_user_id`, `request_id`, `client_ip`, `prev_hash`, `row_hash` to `audit_entries`. Compute `row_hash = sha256(prev_hash || canonical JSON of the row)` in `timeline.add_audit` inside the same transaction, using a per-tenant advisory lock so two writers cannot fork the chain. Change the trigger so `UPDATE` and `DELETE` are always refused, except when `app.allow_demo_reset` is set to `on` by `reset_demo` and the tenant is not production. `medibytes_app` already lacks the privilege from Phase 2; this is the second line.
3.9 **Audit reads.** Log who opens a patient record (action `phi_read`, patient id, user id).
3.10 **Verifier.** `python -m app.tools.verify_audit` walks the chain per tenant and exits non-zero on the first break. Export the newest `row_hash` daily to write-once storage (S3 Object Lock in compliance mode, D3) so a database administrator cannot silently rewrite history.
3.11 **Patient-ownership helper.** One function `get_owned_or_404(db, Model, id)` that checks the object's `patient_id` against the open patient and the user's access. Use it in drafts, alerts, referrals, tasks, discharge print and audit, copying the pattern in `routes/documents.py` (`_get_document`). One test per route that a second patient's object returns 404.

*Phase 3 done when:* with `REQUIRE_IDENTITY` on, no route works without a session, the verifier passes on a fresh seed, and flipping one stored audit row makes the verifier fail in a test.

### Phase 4: repository ports (2–3 weeks, incremental)

> **Detail moved.** The rules, aggregate map, unit of work and migration strategy are in **Part C**. Follow Part C for the shape of the ports; this phase keeps the task order.

Goal: routes and services stop calling `db.query` and `select` directly. Today there are about 185 such calls in 57 files; the count must only go down.

4.1 **Create `backend/app/repositories/`** with `typing.Protocol` interfaces and SQLAlchemy implementations side by side:
   - `EventStore`: `add_event`, `get_event`, `list_events(patient, encounter, type, status, limit, cursor)`, `supersede(event_id, new_event)`.
   - `DraftStore`: create, get, update content, mark approved with committed event id, find by idempotency key.
   - `WorkStore`: tasks, alerts, referrals, investigation requests, document requests (one small class each).
   - `AuditLog`: `append(...)`, `verify(tenant)`.
   - `FileStore` is Phase 5.
4.2 **Move existing code, do not rewrite it.** Start with `services/timeline.py` (`add_event`, `list_events`, `get_state`): they become the `EventStore` implementation. Routes get it through a FastAPI dependency.
4.3 **Move the invariants into the service layer.** Create `services/invariants.py` with functions that raise on: editing an approved event (only approved to superseded is allowed), approving a draft without a committed event, an object whose `patient_id` does not match its parent's, a second supersede of the same event. Call them from the repositories before writing. Keep the SQL triggers and constraints unchanged as defence in depth; a test must show both layers refuse.
4.4 **Contract tests.** Write `backend/tests/contract/` with one set of tests per port, parametrised over an `adapter` fixture. Today the fixture returns the SQLAlchemy adapter only. These tests are what Phase 7 reuses.
4.5 **Ratchet.** Add a CI check that fails when the number of `db.query(`, `db.scalars(`, `db.execute(` and `select(` occurrences outside `repositories/` goes up (compare with a number stored in a file; lower it as you move code).
4.6 **Portable types.** Replace the PostgreSQL-only `xid8` write-once check by the service-layer rule in 4.3 plus the trigger; keep `jsonb`. Convert `varchar[]` columns to JSON arrays only when the owning repository is moved, with a data-copying revision and a downgrade.

*Phase 4 done when:* events, drafts and work items go through ports, the ratchet number has dropped by at least half, and every port has contract tests that pass.

### Phase 5: files out of the database (1 week; needs D3 and D4)

5.1 **Interface.** `FileStore` with `put(key, bytes, mime) -> FileRef(key, size, sha256)`, `get(key) -> bytes`, `stream(key)`, `delete(key)`, `exists(key)`. The current `services/file_store.py` becomes the `DbFileStore` adapter unchanged in behaviour.
5.2 **`S3FileStore`** using `boto3`, server-side encryption on (SSE-KMS), bucket versioning on, no public access, keys exactly as today. Setting `FILE_BACKEND=db|s3`, default `db`.
5.3 **The database keeps the evidence.** `documents.file_sha256` and `file_size_bytes` already exist; make sure every write fills them and every read verifies the SHA-256 and returns an error on mismatch.
5.4 **Migration tool.** `python -m app.tools.move_files --to s3 --dry-run` then without the flag: copies each `stored_files` row to S3, re-downloads and compares SHA-256, writes a report, and only then (separate flag `--delete-from-db`) removes the bytes. It must be restartable and must not hold one transaction across all files.
5.5 **Stream large files.** Use `stream()` for audio and PDFs so a 25 MB file is not held fully in memory.
5.6 **Tests.** Contract tests (4.4) run against both file adapters; S3 runs against a local S3-compatible container in CI (for example MinIO) so no AWS account is needed for tests.

*Phase 5 done when:* the same contract tests pass for both adapters and the move tool report shows zero hash mismatches on the seeded files.

### Phase 6: encryption and secrets (3–5 days; needs D3 and D5)

6.1 Database and disk encryption at rest through the hosting service; confirm it is on and write down how in `docs/security/`. PostgreSQL's own documentation says disk encryption protects only against stolen drives.
6.2 **Field-level encryption** for the most sensitive free-text fields is optional and has costs (no search on encrypted fields). Only do it if D5 requires it, using an envelope key from a key service, never a key in the repository.
6.3 Secrets from the environment or a secrets manager; remove any key from `.env` files that are committed. Run a secret scan in CI (for example gitleaks).
6.4 Turn on `pgaudit` for `ROLE` and `DDL` classes; do not log parameters (that would write PHI into logs).

### Phase 7: prove portability (1 week)

7.1 **Export.** `python -m app.tools.export --out dir/` writes one NDJSON file per table (all rows for the tenant, ids unchanged, timestamps in UTC ISO format) plus `manifest.json` with row counts and a SHA-256 per file.
7.2 **Import.** `python -m app.tools.import --from dir/ --into <empty database>` refuses a non-empty target, loads in foreign-key order inside one transaction, and prints a reconciliation report: row counts and checksums per table against the manifest.
7.3 **Round-trip test.** Seed, export, import into a fresh PostgreSQL database, export again, and compare manifests: they must be identical.
7.4 **MongoDB spike (optional).** Only for `EventStore` and `DraftStore`: write `MongoEventStore` with `pymongo`, a unique index on `(tenant_id, id)`, and a `$jsonSchema` validator. Run the Phase 4 contract tests against it in a local MongoDB container. Multi-document transactions need a replica set, so start the container as a single-node replica set. Record which contract tests cannot pass without extra code (expected: the "child matches parent's patient" check and the write-once check, which now live in `invariants.py`). The spike is a measurement, not a migration.

*Phase 7 done when:* the round-trip test passes, and the spike's report lists every failing contract test with a reason.

### Phase 8: optimise from the numbers (ongoing)

8.1 Turn on `pg_stat_statements` and a slow-statement log at 200 ms on the test PostgreSQL; list the top ten statements by total time after a Phase 0.4 run.
8.2 For each, run `EXPLAIN (ANALYZE, BUFFERS)` (wrap writes in `BEGIN; ...; ROLLBACK;`). Reject plans that scan a table over 100 000 rows for a per-patient query. Index leading with `tenant_id` matches the row-security policy; keep that rule.
8.3 **Dashboard and timeline** (`routes/hospital.py`, `services/timeline.py`): replace the Python loops and N+1 queries with one indexed SQL query each, behind the repository. Compare results with the old code in a test before deleting it.
8.4 **Try the row-security hint** from Supabase's guide: change the policy expression to `(select current_setting('app.tenant_id', true))`. Keep it only if `EXPLAIN` shows a real gain on the scale-check database.
8.5 **Pool size.** Start from the PostgreSQL wiki's rule of cores × 2 plus disks, make sure workers × (pool + overflow) stays under `max_connections`, and change `DATABASE_POOL_SIZE` only with a before and after measurement.
8.6 If a transaction-mode pooler (PgBouncer) is introduced, run migrations over a direct connection; the per-transaction `set_config(..., true)` is safe in principle, but test it with the isolation test from Phase 2.
8.7 Partition `timeline_events` and the large tables by tenant only when a second hospital exists (the older plan already says this).

---

## 6. Timeline

| Weeks | Work |
|---|---|
| 1 | Phase 0, Phase 1 |
| 2 | Phase 2; start Phase 4 (EventStore) |
| 3–4 | Phase 3 (after D2); continue Phase 4 |
| 5 | Phase 5 (after D3 and D4) |
| 6 | Phase 6, Phase 7 |
| 7+ | Phase 8 from the measurements |

These are estimates for one person new to the code. The lead should re-plan after Phase 0.

## 7. Verification: how to prove the database works

Run these in order. Use PowerShell on Windows; the Linux commands are the same without the `$env:` form. A step passes only when its "expect" line is true. Save outputs in `docs/postgresql/baseline.md` (before) and `docs/postgresql/verification-YYYY-MM-DD.md` (after each phase).

**V1. Start a throwaway PostgreSQL 18** (the version CI uses).

```powershell
docker run -d --name mb-pg -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:18
docker exec mb-pg psql -U postgres -c "CREATE DATABASE medibytes_check;"
```
Expect: the container is running and the second command prints `CREATE DATABASE`. Remove it afterwards with `docker rm -f mb-pg`.

**V2. Migrations apply, undo and re-apply.**

```powershell
cd backend
$env:DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/medibytes_check"
alembic upgrade head; alembic downgrade base; alembic upgrade head
```
Expect: no error, and after the last command `alembic current` shows the newest revision. (CI runs the same three commands.)

**V3. Test suites.**

```powershell
python -m pytest -q                                     # SQLite
$env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/medibytes_check"
$env:TEST_CLINICAL_SCHEMA = "0"; python -m pytest -q    # PostgreSQL, ORM-created schema
```
For the clinical schema, create a separate database (`clinical_app`), set `TEST_CLINICAL_SCHEMA=1` and run the files CI runs (`tests/test_auto_commit_labs.py`, `tests/test_clinical_db_review.py`, `tests/test_patient_registration.py`, `tests/test_single_doctor.py`); then try the whole suite and record failures (task 0.2).
Expect: zero failures on SQLite and on PostgreSQL. The old plan counted 753 tests; use the number the run prints now, not that one.

**V4. The repo's own SQL checks** (from `.github/workflows/ci.yml`): load `docs/postgresql/clinical-db/schema.sql`, `queries.sql` and the projected seed into a database, then run `verify.sql` and `coverage.sql`. Expect: every line starts with `PASS`, and the run ends without `FAIL`.

**V5. Structure is what we think.** Run in `psql` against the migrated database (connect as the migrator):

```sql
-- tables (alembic adds one more, alembic_version) and views
SELECT count(*) FILTER (WHERE table_type = 'BASE TABLE') AS tables,
       count(*) FILTER (WHERE table_type = 'VIEW')       AS views
FROM information_schema.tables WHERE table_schema = 'public';
-- every table with tenant_id must have forced row-level security: expect 0 rows
SELECT c.relname FROM pg_class c
JOIN information_schema.columns k ON k.table_name = c.relname AND k.column_name = 'tenant_id' AND k.table_schema = 'public'
WHERE c.relkind = 'r' AND NOT (c.relrowsecurity AND c.relforcerowsecurity);
-- views must run with the caller's rights: expect 0 rows
SELECT relname FROM pg_class WHERE relkind = 'v' AND relnamespace = 'public'::regnamespace
  AND NOT coalesce(reloptions @> ARRAY['security_invoker=true'], false);
```
Expect: 41 tables (40 plus `alembic_version`) and 16 views at the start of this plan, then the new counts after each revision you add; the two other queries return no rows.

**V6. Row-level security binds the application role** (after Phase 2). Connect as `medibytes_app`:

```sql
SELECT count(*) FROM patients;                                   -- no tenant set: expect 0
SELECT set_config('app.tenant_id', 'some_other_tenant', true);   -- (inside BEGIN)
SELECT count(*) FROM patients;                                   -- expect 0
SELECT set_config('app.tenant_id', 'demo_hospital', true);
SELECT count(*) FROM patients;                                   -- expect the seeded count
ALTER TABLE patients DISABLE ROW LEVEL SECURITY;                 -- expect: permission denied
```
The automated version is `tests/test_rls_isolation.py`; it must run in CI as a non-superuser.

**V7. Protections refuse what they should.** As `medibytes_app`, inside a transaction you roll back:

```sql
UPDATE timeline_events SET body_text = 'x' WHERE status = 'approved';  -- expect: write-once error
UPDATE audit_entries SET action = 'x';                                  -- expect: permission denied
DELETE FROM audit_entries;                                              -- expect: permission denied
INSERT INTO stored_files (tenant_id, key, content, size_bytes, sha256)
  VALUES ('demo_hospital', '../x', 'a'::bytea, 1, repeat('0', 64));     -- expect: check constraint violation
```
Expect: each statement fails with the stated error. (The write-once trigger allows changes only inside the transaction that inserted the row, so run the first statement in a new transaction.)

**V8. Identity is enforced** (after Phase 1.4 and Phase 3). With `REQUIRE_IDENTITY=1`: a request with no session returns 401; a request with a made-up `X-User-Id` is ignored; a nurse session calling an Admin-only action returns 403; a second patient's draft id returns 404. These are tests, not manual checks.

**V9. Files are intact.**

```sql
SELECT count(*) FROM stored_files WHERE sha256 <> encode(sha256(content), 'hex');   -- expect 0
SELECT count(*) FROM documents d
 WHERE d.path IS NOT NULL AND d.path <> ''
   AND NOT EXISTS (SELECT 1 FROM stored_files f WHERE f.tenant_id = d.tenant_id AND f.key = d.path);  -- expect 0
```
After Phase 5, run the move tool's `--dry-run` and expect a report with zero mismatches and zero missing keys.

**V10. Latency.**
1. Scale check: `psql -v n=20000 -f docs/postgresql/clinical-db/scale_check.sql` on a throwaway database after the seed load, then run `queries.sql` statements with `EXPLAIN (ANALYZE, BUFFERS)`. Expect each per-patient query under 100 ms, the target in the older plan (it reported 1 to 61 ms on its own hardware). Compare with your own baseline, not only with those figures.
2. Application level: repeat Phase 0.4 after each phase. Expect no route's p50 more than 20% above baseline (a threshold we chose, not a standard), and a visible drop on the dashboard, timeline and upload routes after Phases 1 and 8.
3. For any change you claim as an optimisation, attach the `EXPLAIN (ANALYZE, BUFFERS)` output before and after.

**V11. Audit chain** (after Phase 3). `python -m app.tools.verify_audit` exits 0 on a fresh seed; a test that changes one stored row makes it exit non-zero and name the row.

**V12. Portability** (after Phase 7). Export, import into an empty database, export again: the two manifests are identical, the import report shows equal row counts and checksums for every table, and the contract tests pass on the SQLAlchemy adapter (and, for the spike, the failures on the Mongo adapter are listed with reasons).

**V13. Backup and restore drill** (needs D3). Take a backup, restore to a new database, run V5 and V9 against it. Expect: identical counts and zero hash mismatches. Do this once before any real patient data is stored.

## 8. Definition of done for the whole plan

- V1 to V13 pass and their output is saved in `docs/postgresql/`.
- No route works without a session when `REQUIRE_IDENTITY` is on, and the application connects as a role that cannot bypass row security.
- The audit chain verifies and its head is stored outside the database.
- Events, drafts and work items are reached only through repositories, and the same contract tests pass on at least the SQLAlchemy adapters for database and file storage.
- The baseline and final latency tables are in the repository, with the explanation for any route that got slower.

## 9. Known gaps in this plan

- Nothing here was executed by the author; Phase 0 is where wrong commands get fixed.
- The latency research found no authoritative OLTP latency budget, so the thresholds in V10 are the older plan's target and a regression rule we picked.
- psycopg 3's binary handling of `bytea` is unverified; measure upload and download time before and after Phase 5.
- The MongoDB claims about missing foreign keys, row security and triggers are the author's understanding of the product, not cited; Phase 7.4 tests them.
- DPDP, ABDM and HIPAA obligations need a legal reading of the primary texts (D5).
- The identity-provider comparison (Keycloak, Authentik, Auth0, Cognito, Entra) was not researched; D2 may need that first.


---

# Part B. Authentication and authorization: design and implementation

Read section 4 of `research/technical-medibytes-database-2026-12-14.md` first. This part turns it into tasks. It replaces Phase 3 tasks 3.1 to 3.7 and 3.11.

## B1. Principles

1. **Authenticate once, at the edge.** One middleware turns a session cookie into an `Identity`. No other code reads identity headers.
2. **Deny by default.** A route with no authorization dependency is a test failure, not a silent open door.
3. **Four checks, in order, on every clinical request:** who are you (session), may your role do this action (RBAC, exists today), may you see this patient (scope), does the object belong to that patient (ownership).
4. **Tenant isolation in the database (PostgreSQL row-level security, a bonus), authorization in the application (portable).** Patient scope is not done with row-level security on purpose: that feature is PostgreSQL-only and would block a later move to another database.
5. **The new identity tables are built portable from day one** (Part C rules), so they are the first proof that the architecture works.
6. **Every login, denial, grant and break-glass use is audited** with user id, request id and IP.

## B2. Data model

All new tables follow the Part C rules: ids are application-generated strings, timestamps are UTC instants set by the application, no database-generated values, no PostgreSQL-only types. `users` already exists (`tenant_id, id, display_name, role, is_person, email, password_hash, is_active`). Passwords move out of `users` into `credentials`; leave `users.password_hash` unused and drop it in a later revision.

| Table | Purpose | Key columns |
|---|---|---|
| `credentials` | One row per person who can sign in | `tenant_id, user_id` (key), `password_hash` (Argon2id string), `password_changed_at`, `must_change` (bool), `failed_count`, `locked_until`, `mfa_secret_enc` (null until MFA exists) |
| `sessions` | Server-side sessions | `tenant_id, id` (key; the SHA-256 of the cookie token, never the token), `user_id`, `created_at`, `last_seen_at`, `idle_expires_at`, `absolute_expires_at`, `revoked_at`, `reauth_at`, `ip`, `user_agent_hash`, `csrf_secret` |
| `care_team` | Which staff may see which patient | `tenant_id, id` (key), `user_id`, `patient_id`, `encounter_id` (nullable), `relation` (`attending`, `covering`, `nurse`, `consult`), `starts_at`, `ends_at` (nullable), `assigned_by` |
| `break_glass` | Emergency access outside the care team | `tenant_id, id` (key), `user_id`, `patient_id`, `reason` (required text), `granted_at`, `expires_at`, `reviewed_by`, `reviewed_at` |
| `api_clients` | System actors such as the hospital link | `tenant_id, id` (key), `name`, `secret_hash`, `role` (`integration`), `is_active`, `last_used_at` |
| `login_attempts` | IP throttling that works across several worker processes | `tenant_id, id` (key), `ip`, `user_id` (nullable), `at`, `success` |

Indexes (needed by the queries below, and portable to any database that supports compound indexes): `sessions(tenant_id, user_id)`, `sessions(tenant_id, absolute_expires_at)` for cleanup, `care_team(tenant_id, user_id, patient_id)`, `care_team(tenant_id, patient_id)`, `break_glass(tenant_id, user_id, patient_id, expires_at)`, `login_attempts(tenant_id, ip, at)`.

PostgreSQL implementation: a new Alembic revision `0011_auth` (after `0009_roles` and `0010_audit_chain` from Phases 2 and 3), SQL in `backend/alembic/sql/0011_auth.sql`, with `tenant_id` first in every key and foreign keys to `users (tenant_id, id)`, the same style as `0001_core.sql`. Add each table to forced row-level security the way `0008_stored_files.sql` does. Grant `medibytes_app` the usual four privileges.

## B3. Components (the ports)

All live in `backend/app/auth/` and depend on nothing but standard Python and the domain types, so any database or identity provider can sit behind them.

```python
# backend/app/auth/ports.py  (sketch, not final code)
@dataclass(frozen=True)
class Identity:
    user_id: str; tenant_id: str; role: str; display_name: str
    session_id: str | None; is_system: bool = False; reauth_at: datetime | None = None

class Authenticator(Protocol):          # who are you?
    def login(self, username: str, secret: str, ip: str) -> Identity | None: ...
class CredentialStore(Protocol):
    def get(self, tenant: str, user_id: str) -> Credential | None: ...
    def record_failure(...); def record_success(...); def set_password(...)
class SessionStore(Protocol):           # could be Redis or DynamoDB with a TTL later
    def create(self, identity, ip, ua) -> str: ...        # returns the raw token once
    def resolve(self, token: str) -> Identity | None: ... # checks idle and absolute expiry
    def touch(self, session_id): ...; def revoke(self, session_id): ...; def revoke_all(self, user_id): ...
class CareTeamStore(Protocol):
    def has_access(self, user_id, patient_id, at) -> bool: ...
    def active_break_glass(self, user_id, patient_id, at) -> BreakGlass | None: ...
class AccessPolicy(Protocol):           # may this identity do this?
    def can(self, identity, action) -> bool: ...
    def can_see_patient(self, identity, patient_id) -> Decision: ...   # allow | deny | allow_break_glass
class PasswordHasher(Protocol):
    def hash(self, password) -> str: ...; def verify(self, stored, password) -> bool: ...
```

Implementations to write first: `LocalPasswordAuthenticator` (Argon2id through `PasswordHasher`), `SqlCredentialStore`, `SqlSessionStore`, `SqlCareTeamStore`, `RoleAccessPolicy` (wraps today's `PERMISSIONS` dictionary in `identity.py`). Later, `OidcAuthenticator` replaces the first one without any other change (decision D2).

## B4. Flows

**Login** (`POST /api/auth/login`, body username and password):
1. Reject if the IP has too many recent rows in `login_attempts` (default: 10 failures in 10 minutes, our choice).
2. Look up the user by email (case-insensitive). If unknown, still run a dummy hash verification so timing does not reveal whether the user exists. Always answer with the same message.
3. If `locked_until` is in the future, answer with the same generic message. Otherwise verify the password; on failure increment `failed_count`, and after 5 failures set `locked_until` 15 minutes ahead (our defaults). Write an audit row and a `login_attempts` row either way.
4. On success: reset `failed_count`, create a session (256-bit random token from `secrets.token_urlsafe(32)`, store only its SHA-256), set the cookie `HttpOnly; Secure; SameSite=Lax; Path=/api`, return the user and allowed actions. If `must_change` is set, only the change-password route works.

**Every request** (middleware replacing `identity_middleware` in `main.py`):
1. Read the cookie; `SessionStore.resolve` returns an `Identity` or nothing. Update `last_seen_at` and the idle expiry at most once a minute (to avoid a write on every request).
2. No identity: public routes pass (an explicit allowlist: `/api/auth/login`, `/api/health`); everything else is 401.
3. Put the identity in a `ContextVar` (the same way `identity.py` does today) and let the database session set `app.tenant_id` and `app.user_id` in its single `set_config` call (task 1.5).
4. State-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`) also need the header `X-CSRF-Token` equal to an HMAC of the session's `csrf_secret`, which the server returns with the login response. `SameSite=Lax` alone is not enough if another site can embed or script against the app.

**Opening a patient** (replaces `require_browsable_patient`, `identity.py`):
1. The patient comes from the path or the `X-Patient-Id` header, as today. The server never trusts it without the next steps.
2. `AccessPolicy.can_see_patient`: roles with scope `all` pass; others need an active `care_team` row (now between `starts_at` and `ends_at`) or an active `break_glass` row.
3. If neither: 403 with a message that offers break-glass; do not reveal whether the patient exists to someone with no access.
4. Every allowed open writes a `phi_read` audit row (rate-limited to one per user, patient and 10 minutes so the audit table does not flood).

**Break-glass** (`POST /api/patients/{id}/break-glass`, body a reason of at least 10 characters): creates a `break_glass` row valid for 4 hours (our default), writes an audit row of type `break_glass`, and creates a review task for the Admin role. The Admin marks it reviewed (`reviewed_by`, `reviewed_at`); unreviewed grants older than 24 hours show on the dashboard.

**Approving a note or draft:** `require("approve_draft")`, then patient scope, then ownership of the draft, then step-up: if `identity.reauth_at` is older than 10 minutes (our default), return 401 with code `reauth_required`; the client shows a password prompt, calls `POST /api/auth/reauth`, and retries. The signer name and user id come from the identity, never from the request body.

**System actors** (`Authorization: Bearer <secret>`): look up `api_clients` by id from the header `X-Client-Id`, compare the SHA-256 of the secret with `secret_hash` using `hmac.compare_digest`, return an `Identity` with `is_system=True` and role `integration`. Only the `ingest` action allows it. This replaces the fixed `X-System-Id: sys_hms`.

**Logout:** revoke the session row, clear the cookie. **Password change or admin reset:** revoke all sessions for the user.

## B5. Authorization rules

**Layer 1, action (RBAC).** Keep the `PERMISSIONS` dictionary in `identity.py` as the source of truth for now; `RoleAccessPolicy.can` reads it. Today the Admin role is named `doctor` and holds nearly every action, `senior_doctor` has `transcribe_voice`, `work_task`, `refer`, `discharge_report`, `junior_doctor` has `transcribe_voice`, `work_task`, `discharge_report`, and `nurse` has `transcribe_voice` and `work_task`. Do not change who may do what in this plan; the lead may.

**Layer 2, tenant.** Always from the session. No route accepts a tenant id from the client.

**Layer 3, patient scope.** Configured per role in `backend/app/auth/scope.py`: `ALL` or `CARE_TEAM`. Default (decision D6): `doctor` and `senior_doctor` are `ALL`, `junior_doctor` and `nurse` are `CARE_TEAM`. The setting `PATIENT_SCOPE_MODE` has three values:
- `off`: layer 3 is skipped (today's behaviour).
- `audit`: layer 3 runs, a would-be denial is logged and audited as `scope_denied_audit_only`, the request continues. Use for the first weeks, so the care-team data can be filled and corrected without locking staff out.
- `enforce`: denial returns 403.

Populate `care_team` from data that already exists: the encounter's `attending_user_id`, users who signed events for the patient, and tasks assigned to a user for that patient. Provide `POST /api/patients/{id}/care-team` (Admin only) to add or end entries.

**Layer 4, ownership.** One helper, `get_owned_or_404(db, Model, object_id)`, loads the object, checks `obj.patient_id` equals the open patient and that layer 3 passes, and returns 404 (not 403) otherwise so ids cannot be probed. Use it in drafts, alerts, referrals, tasks, document requests, investigations, discharge print and the audit routes. The pattern exists in `routes/documents.py` (`_get_document`).

**Layer 5, separation of duties (optional, later).** A second person for high-risk medicine orders. Not part of this plan; note it for the lead.

**Deny by default, enforced in code.** In `backend/app/routes/__init__.py`, include every router with `dependencies=[Depends(authenticated)]` in addition to today's patient check, so a route cannot forget authentication. `authenticated` raises 401 when there is no identity. Public routes are listed in one `PUBLIC_ROUTES` set. A test (B8, test 1) walks every route and fails if a route has neither `authenticated` nor `require(...)`.

## B6. Implementation tasks

Do them in this order; each is one pull request. "Needs" means the earlier task must be merged.

| # | Task | Files | Needs |
|---|---|---|---|
| B-1 | Add `backend/app/auth/` package: `ports.py` (above), `hashing.py` (Argon2id `PasswordHasher`; `argon2-cffi` needs D4-style approval), `scope.py`. Unit tests for hashing (hash and verify, wrong password, rehash when parameters change). | new | D2, D4 |
| B-2 | Revision `0011_auth` with the six tables, indexes, RLS and grants; `downgrade` drops them. SQLAlchemy models in `backend/app/models_ext/auth.py` following `models_ext/transcription.py`. | alembic, models | Phase 2 |
| B-3 | `SqlCredentialStore`, `SqlSessionStore`, `SqlCareTeamStore` and tests: create, resolve, idle expiry, absolute expiry, revoke, revoke-all, lockout counters. Use the clock in `app/clock.py` so tests can move time. | `auth/sql_*.py` | B-1, B-2 |
| B-4 | Seed credentials for the demo staff from environment variables (`DEMO_PASSWORD_<USERID>`), never from the repository. In `seed.py` only when `REQUIRE_IDENTITY` is on. | `seed.py`, `identity.seed_database_users` | B-3 |
| B-5 | `routes/auth.py`: `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/reauth`, `POST /auth/change-password`. Generic error messages; audit rows. | new | B-3 |
| B-6 | Replace `identity_middleware` with session resolution plus CSRF check. With `REQUIRE_IDENTITY` off, keep the demo behaviour so the existing tests still pass; with it on, the new behaviour. Put `Identity` in the `ContextVar`; `acting_user()` and `acting_name()` read from it. | `main.py`, `identity.py` | B-5 |
| B-7 | Set `app.user_id` in `_set_local_tenant` (`db.py`) from the identity. | `db.py` | B-6 |
| B-8 | `authenticated` dependency on every router and the `PUBLIC_ROUTES` set; route inventory test. | `routes/__init__.py`, `tests/test_route_inventory.py` | B-6 |
| B-9 | `AccessPolicy` with scope modes; replace `require_browsable_patient`; `get_owned_or_404` and its use in the routes listed in layer 4; `care_team` and `break_glass` routes. Start in `audit` mode. | `identity.py`, `routes/*` | B-8 |
| B-10 | Signer from identity: `routes/drafts.py` (`body.approved_by`), accept-tasks `actor`, `progress_notes` report; step-up with `reauth_at`. | routes, `DraftReview.tsx` | B-9 |
| B-11 | API clients and bearer auth for `/ingest/*`; remove `X-System-Id`. | `identity.py`, `routes/integration.py` | B-6 |
| B-12 | Frontend: login page; `apiFetch` uses `credentials: "include"` and the CSRF header and no longer sends `X-User-Id`; remove the `Sign in as` select (`components/Chrome.tsx`) and the `session.setUser` calls (`components/Shell.tsx`, `api.ts`) when identity is enforced; handle 401 (go to login) and `reauth_required` (password prompt). Keep the select in demo mode only. | `frontend/src/*` | B-5 |
| B-13 | Audit events for login, failure, logout, lockout, denial, grant, break-glass, `phi_read` (uses the chain from tasks 3.8 to 3.10). | `timeline.add_audit` | Phase 3.8 |
| B-14 | Turn `PATIENT_SCOPE_MODE` to `enforce` after the lead reviews the `audit`-mode report. | config | B-9, D6 |
| B-15 | Optional: TOTP for doctors (`mfa_secret_enc`, encrypted with a key from the secrets manager). | later | D7 |

## B7. Settings (all configurable, defaults are our choice)

`REQUIRE_IDENTITY` (default off until B-12 is merged), `SESSION_IDLE_MINUTES=30`, `SESSION_ABSOLUTE_HOURS=12`, `REAUTH_MINUTES=10`, `LOGIN_MAX_FAILURES=5`, `LOGIN_LOCK_MINUTES=15`, `IP_THROTTLE_FAILURES=10`, `IP_THROTTLE_WINDOW_MINUTES=10`, `BREAK_GLASS_HOURS=4`, `PATIENT_SCOPE_MODE=off|audit|enforce`, `COOKIE_SECURE=true` in production. None of these numbers comes from a standard; the lead confirms them (D7).

## B8. Tests for this part

1. **Route inventory:** every route in `app.routes` has `authenticated` or `require(...)` in its dependency tree, except `PUBLIC_ROUTES`. Fails on a new open route.
2. **No identity, no data:** with `REQUIRE_IDENTITY=1`, every non-public route answers 401 without a cookie; a forged `X-User-Id` header changes nothing.
3. **Session lifecycle:** idle expiry, absolute expiry, logout, revoke-all, and a token that was valid before the password changed.
4. **Login hardening:** same error text for unknown user and wrong password; lockout after the configured failures; IP throttle across two clients; a unit check that the dummy hash path runs for unknown users.
5. **CSRF:** a `POST` without the token is 403; with it, 200.
6. **RBAC matrix:** for each role and each action in `PERMISSIONS`, assert the allowed and denied result (generate it from the dictionary so it stays in step).
7. **Patient scope:** nurse without a care-team row gets 403 in `enforce`, and the audit-only row in `audit`; with a row, 200; with break-glass, 200 and an audit row; after `expires_at`, 403.
8. **Ownership:** for every route in layer 4, a draft, alert, referral or task of another patient returns 404.
9. **Signer integrity:** an approval request whose body names another person records the session user.
10. **Step-up:** approval with a stale `reauth_at` returns `reauth_required`; after `POST /auth/reauth` it succeeds.
11. **Audit:** each of the events in B-13 exists after the matching action, with user id, request id and IP.
12. **Database context:** inside a request, `current_setting('app.user_id', true)` equals the session user (read through a test-only route or a trigger test).

---

# Part C. Portable data architecture

Goal: PostgreSQL now; another database later (Amazon Aurora or RDS PostgreSQL, MongoDB, DynamoDB, or something else) by writing one adapter, not by rewriting the application. This part defines what "portable" means in rules a reviewer can check.

## C1. The portability contract (rules for all new and changed code)

| # | Rule | Reason |
|---|---|---|
| R1 | Ids are strings created by the application: `prefix_` plus a ULID or UUIDv7 (time-sortable). Never database sequences or auto-increment. Existing ids stay; today's `new_id` (`timeline.py`) makes a prefix plus 12 hex characters (48 random bits); change it for new rows only, the columns are `varchar(64)`. | Every database accepts strings; sortable ids give cheap keyset paging. |
| R2 | Every row and document has `tenant_id`, and every repository method takes the tenant from the caller's identity. The adapter adds it to every query. | Same isolation in a database with no row-level security. |
| R3 | Timestamps are UTC instants set by the application (`app/clock.py`). Hospital local time is a display rule only (`dates.py`). Do not rely on `DEFAULT now()`. | Databases disagree about time zones. |
| R4 | Nested or variable data is a JSON object inside the record. Domain code never sees PostgreSQL arrays, `tsvector` or `xid8`; adapters translate. | Those types do not exist elsewhere. |
| R5 | Business rules live in Python (`services/invariants.py`). Triggers, `CHECK`s, foreign keys, views and row-level security stay in PostgreSQL as a **second line**, never the only line. | The next database may have none of them. |
| R6 | No joins in domain code. A repository returns an aggregate or a named projection; combining aggregates happens in services. | Document and key-value stores have no joins. |
| R7 | Mutable aggregates carry an integer `version`. An update succeeds only if the stored version equals the one read, and it increments. | Safe concurrent edits without row locks. |
| R8 | Lists are paged by a cursor (the last `(occurred_at, id)` seen), not by `OFFSET`. | Works in every store and stays fast. |
| R9 | Full-text search is behind a `SearchPort`. PostgreSQL implements it with the existing `tsvector` index on `note_claims`; another store plugs in its own. | Search is the least portable feature. |
| R10 | Files are behind `FileStore` (Phase 5). The database holds only key, size, SHA-256, MIME type. | Object storage is the norm elsewhere. |
| R11 | Money and exact numbers are `Decimal` in the domain; adapters store them as decimal, `Decimal128` or string. Never floats. | Rounding. |
| R12 | Enumerations are strings validated in the domain. PostgreSQL `CHECK`s repeat them. | No database enum types needed. |
| R13 | One aggregate is one atomic write. Anything that must change several aggregates together goes through `UnitOfWork` (C4). | Not every database has multi-record transactions. |
| R14 | Anything sent to another system is written to the outbox table in the same unit of work (`outbound_messages` already does this). | No lost messages without distributed transactions. |

## C2. Layers

```
routes (HTTP only)             -> no database imports
   |
use cases / services           -> business rules, invariants.py, UnitOfWork
   |
domain types (pydantic)        -> Patient, Event, Draft, WorkItem, AuditRecord, Identity ...
   |
ports (typing.Protocol)        -> EventStore, DraftStore, WorkStore, PatientStore,
   |                              AuditLog, FileStore, SearchPort, identity ports (Part B)
adapters                       -> postgres/ (SQLAlchemy, Alembic)   <- exists today
                                  memory/ (dictionaries, for tests)
                                  s3/ (files)
                                  mongo/ (spike, Phase 7)
```

The SQLAlchemy models in `models.py` and `models_ext/` stay inside the PostgreSQL adapter. A small mapper turns an ORM row into a domain object and back. Routes and services stop importing `models` and `sqlalchemy` (enforced by the ratchet in task 4.5 and the lint in C7).

The database is chosen by one setting, `DB_BACKEND=postgres` (default), later `mongo`; a factory function builds the unit of work for it. Nothing else knows which one is active.

**Build order to limit risk:** new code (the Part B identity tables) is written portable from the first line. Old code moves behind ports one aggregate at a time, and every move is its own pull request with the full test suite green.

## C3. Aggregates and how each store maps

An aggregate is a group of records that always change together and are read together. These are the aggregates in this schema.

| Aggregate | PostgreSQL today | MongoDB | DynamoDB (single-table idea) | Notes |
|---|---|---|---|---|
| Identity | `users`, `credentials`, `sessions`, `api_clients`, `login_attempts` | one collection each; TTL index on `sessions` | `PK=T#tenant`, `SK=USER#id`; sessions with a TTL attribute | Part B |
| Care scope | `care_team`, `break_glass` | one collection each | `PK=T#tenant#P#patient`, `SK=CARE#user#id` | Read by patient and by user: needs two indexes |
| Patient | `patients`, `encounters` | `patients` with encounters embedded while the list stays small, else a separate collection | `PK=T#t#P#patient`, `SK=PROFILE`, `SK=ENC#id` | |
| Clinical record | `timeline_events` (immutable, `payload jsonb`) | `events`, one document per event, unique `(tenant_id, id)`, index `(tenant_id, patient_id, occurred_at)` | `PK=T#t#P#patient`, `SK=EVT#occurred_at#id` | The natural document shape; supersede is the only update |
| Draft | `drafts` (`content jsonb`) | `drafts` with `content` embedded | `SK=DRAFT#id` | `version` for concurrent edits |
| Work items | `tasks`, `alerts`, `referrals`, `investigation_requests`, `document_requests`, `f06_reconciliation_decisions` | one collection each, `(tenant_id, patient_id, status)` index | `SK=TASK#...` plus an index on `(assignee_role, status)` | Dashboard reads by role and status |
| Document metadata | `documents` | `documents` | `SK=DOC#id` | Bytes in `FileStore` |
| Audit | `audit_entries` | `audit` (insert-only role, hash chain) | `SK=AUD#time#id` | Chain head exported outside |
| Billing and credits | `bill_line_items`, `claim_reviews`, `tariff_items`, `credit_account`, `credit_ledger` | collections | by patient or tenant | Money as `Decimal128` or string |
| Integration | `outbound_messages`, `integration_syncs`, `transcription_jobs`, `llm_calls`, `intake_captures` | collections | by tenant and status | Outbox needs "due" queries |
| Derived facts and views | 8 fact tables, 16 views (unused by the app today) | **not migrated**; rebuild from events if ever needed | not migrated | Decision D1 |

For DynamoDB, AWS's relational-modeling guidance (in the research) says to design from access patterns and that there are no joins. The keys above are a starting sketch to check against the real queries from Phase 0.4, not a finished design.

## C4. Transactions, consistency and the unit of work

Most writes touch one aggregate. A few touch several. The important one is **approving a draft**: it writes an approved event, marks the draft approved with `committed_event_id`, writes an audit row, may create tasks and an outbox message, and stores the rendered note file.

```python
class UnitOfWork(Protocol):
    events: EventStore; drafts: DraftStore; work: WorkStore
    audit: AuditLog; outbox: Outbox; files: FileStore
    def __enter__(self) -> "UnitOfWork": ...
    def __exit__(self, *exc): ...      # rolls back unless commit() was called
    def commit(self) -> None: ...
```

- **PostgreSQL adapter:** one database transaction. This is today's behaviour, just behind the interface.
- **MongoDB adapter:** a multi-document transaction on a replica set (default limit one minute; concurrent writes to the same document conflict, per MongoDB's documentation). If the target cannot do transactions, use the safe order below.
- **Safe order without transactions:** (1) write the event with an idempotency key; (2) write the draft update carrying `committed_event_id`; (3) write audit and outbox. A repeated request finds the event by its idempotency key and continues from step 2. A "reconcile" job finds drafts without a committed event and events without a draft update. `drafts.idempotency_key` already exists for this.
- **Concurrency:** `version` checks (R7) reject a lost update with a clear 409 message instead of overwriting.
- **File first, row second:** write the file, then the row that points at it; a nightly job removes files no row references. (With `DbFileStore` this is automatic because both are in one transaction.)

## C5. Schema and migration strategy across databases

1. **PostgreSQL stays on Alembic** (`backend/alembic/`). Do not edit old revisions; new revisions only; each with a working `downgrade`.
2. **A neutral schema manifest** `backend/app/schema/manifest.py` lists, per collection or table: name, key fields, unique constraints, required fields with types, indexes, and the schema version. It is written by hand once and is the contract for every adapter. Each adapter has `ensure_schema()`: PostgreSQL checks the live schema against the manifest; Mongo creates collections, indexes and `$jsonSchema` validators from it.
3. **Drift test:** a test reads the manifest and the live PostgreSQL catalog and fails if a unique key or index in the manifest is missing in PostgreSQL, or the reverse. This keeps the manifest honest.
4. **Data versioning:** records that hold JSON already carry `schema_version` (`drafts.schema_version`); do the same for events (`payload` shape) so an importer can upgrade old records.
5. **Moving data between databases** uses the export and import tools of Phase 7: export through each adapter's `BulkReader` to NDJSON (ids and timestamps unchanged, manifest with counts and SHA-256), import through the target's `BulkWriter` in dependency order, then run the reconciliation report. The tools never read the database directly, so they work for any adapter.
6. **Cut-over runbook** (write it as `docs/postgresql/migration-runbook.md` in task C-9): freeze writes (maintenance window), take a backup, export, import to the new store, run V12, run the full contract suite against the new adapter, switch `DB_BACKEND`, smoke-test, keep the old database untouched for a rollback period. Rolling back means switching the setting back. For zero downtime, use the outbox or change-data-capture to stream changes during the copy (MongoDB's Relational Migrator and Debezium exist for this; check current documentation, the research found conflicting statements about snapshot versus continuous mode).

## C6. What to do when a new database is added

A checklist for whoever writes the next adapter:
1. Implement every port against the new store, in `backend/app/adapters/<name>/`.
2. Run the contract tests (`backend/tests/contract/`) with `DB_BACKEND=<name>`; list failures; for each, either fix the adapter or document it as unsupported with the reason.
3. Implement `ensure_schema()` from the manifest, `BulkReader` and `BulkWriter`.
4. Re-run V12 (round trip) in both directions.
5. Load test the dashboard, timeline and approval flows (Phase 8 method) and compare with the baseline.
6. Add the new database to CI behind its own job.

## C7. Implementation tasks

| # | Task | Files | Needs |
|---|---|---|---|
| C-1 | Create `backend/app/domain/` with pydantic types for the identity aggregate first (new, so born portable), then `Event`, `Draft`, `WorkItem`, `AuditRecord`. No imports from `sqlalchemy` or `models`. | new | Phase 0 |
| C-2 | Create `backend/app/ports/` (Protocols) and `backend/app/adapters/postgres/` with the SQLAlchemy implementations and mappers. The Part B stores are the first ones written this way. | new | C-1 |
| C-3 | `UnitOfWork` and a factory chosen by `DB_BACKEND`; FastAPI dependency `get_uow()` next to `get_db()`. | `db.py`, new | C-2 |
| C-4 | `services/invariants.py`; move write-once, approval-needs-event, patient-match and single-supersede rules there; both layers tested (Python raises; SQL also refuses). | services | C-2 |
| C-5 | Move events (`timeline.py`) behind `EventStore`; then drafts; then work items; then audit. Change routes to take the unit of work. After each move, lower the ratchet number (task 4.5). | many | C-3 |
| C-6 | `version` column on mutable aggregates (new revision, default 0) and the 409 behaviour. | alembic, repositories | C-5 |
| C-7 | `SearchPort` with the PostgreSQL implementation (existing `note_claims.search`). | services | C-5 |
| C-8 | `schema/manifest.py`, `ensure_schema()` for PostgreSQL, and the drift test. | new | C-2 |
| C-9 | `BulkReader`, `BulkWriter`, the export and import tools and `migration-runbook.md` (Phase 7.1 to 7.3). | tools | C-5, C-8 |
| C-10 | Contract tests per port, parametrised over `DB_BACKEND`; CI runs them for each adapter that exists, including the in-memory one. | `tests/contract/` | C-5 |
| C-11 | Portability lint (below) in CI. | `tools/portability_lint.py` | C-2 |
| C-12 | Optional: `adapters/mongo/` for `EventStore` and `DraftStore` (Phase 7.4). | new | C-10, D4 |

**Portability lint (`tools/portability_lint.py`).** A small script CI runs. It fails if, outside `backend/app/adapters/` and `backend/alembic/`: a file imports `sqlalchemy.dialects`, `psycopg`, or `models` / `models_ext`; a string contains `jsonb`, `tsvector`, `xid8`, `ON CONFLICT`, `set_config`, `pg_`; or a call to `.query(`, `select(`, `.execute(` appears. It compares counts with a stored baseline, so existing violations are allowed to shrink but not to grow.

## C8. Tests for this part

1. **Contract tests** (C-10): the same assertions for every adapter: create and read each aggregate; supersede an event once and fail the second time; update with a stale `version` fails; tenant isolation (a record of tenant A is not returned for tenant B); keyset paging returns each record exactly once; idempotent approve (calling twice creates one event); unit of work rolls back everything on an exception.
2. **Invariant tests** (C-4): each rule is refused by the Python layer on its own (use the in-memory fake adapter) and by PostgreSQL's trigger or constraint on its own (raw SQL).
3. **In-memory adapter:** write a tiny `adapters/memory/` that implements the ports with dictionaries. It runs the contract tests with no database, proves the ports are not secretly PostgreSQL, and makes service tests fast.
4. **Manifest drift** (C-8) and **portability lint** (C-11) in CI.
5. **Round trip** (Phase 7.3 and V12): PostgreSQL to export to a fresh PostgreSQL gives identical manifests; also PostgreSQL to memory to PostgreSQL, which exercises both bulk interfaces with no second database installed.

---

## Updated timeline

| Weeks | Work |
|---|---|
| 1 | Phase 0, Phase 1; start C-1, C-2 |
| 2 | Phase 2; B-1 to B-3 |
| 3 | B-4 to B-8 (needs D2, D4); C-3, C-4 |
| 4 | B-9 to B-13 (audit mode); C-5 for events and drafts |
| 5 | C-5 for work items and audit, C-6, C-8; Phase 5 |
| 6 | B-14 (after the lead reviews the audit-mode report); C-7, C-9, C-10, C-11 |
| 7+ | Phase 6, Phase 7 spike, Phase 8, B-15 |

Estimates for one person new to the code; the lead should re-plan after Phase 0. Parts B and C run in parallel only if two people work on them and agree on `app/auth/` and `app/ports/` first.

## Additional verification (adds to section 7)

**V14. Authentication works end to end.** With `REQUIRE_IDENTITY=1` against the migrated database:
1. `curl -i http://localhost:8000/api/meta` returns `401`.
2. `curl -i -H "X-User-Id: u_meera" http://localhost:8000/api/meta` still returns `401` (the old header is ignored).
3. `POST /api/auth/login` with the right password returns `200` and a `Set-Cookie` with `HttpOnly` and `SameSite=Lax` (and `Secure` over HTTPS); a wrong password returns the same body as an unknown user; after five wrong attempts the account answers as locked.
4. With the cookie, `GET /api/meta` is `200`; a `POST` without `X-CSRF-Token` is `403`.
5. In `psql`: `SELECT length(id) FROM sessions LIMIT 1` is 64 (a SHA-256 in hex, not the raw token), and `\d sessions` shows no column that could hold the raw token.
6. `POST /api/auth/logout`, then the old cookie returns `401`.
Expect each result as written. These checks are also tests in B8, items 2 to 5.

**V15. Authorization works.** Run `python -m pytest -q tests/test_route_inventory.py tests/test_rbac_matrix.py tests/test_patient_scope.py tests/test_ownership.py` (B-8 and B-9 create these files; `test_patient_scope.py` already exists in the repo and will be extended). Expect all pass, including: a nurse with no care-team row is denied in `enforce` and logged in `audit`; another patient's draft returns 404; break-glass opens the record and leaves an audit row and a review task.

**V16. Audit covers authentication.** After V14 and V15, `SELECT action, count(*) FROM audit_entries GROUP BY action` lists login, login failure, logout, lockout, denial, break-glass and `phi_read`; `python -m app.tools.verify_audit` exits 0.

**V17. The architecture is portable.**
1. `python tools/portability_lint.py` exits 0 and prints the violation count; the number in each pull request is not higher than on `main`.
2. `DB_BACKEND=memory python -m pytest -q tests/contract` passes with no database running; the same command with `DB_BACKEND=postgres` passes too.
3. The manifest drift test passes.
4. Round trip PostgreSQL to memory to PostgreSQL: the final manifest equals the first; the report shows equal counts and checksums per table.
5. For the optional MongoDB spike: `DB_BACKEND=mongo python -m pytest -q tests/contract -k "events or drafts"`; the report lists passing tests and each failing one with its reason.

## Updated definition of done (adds to section 8)

- No route is reachable without a session when `REQUIRE_IDENTITY` is on; the route inventory test enforces it.
- `PATIENT_SCOPE_MODE=enforce` has run for at least one agreed review period after `audit` mode, with the lead's sign-off on the denial report.
- Events, drafts, work items, audit and files are reached only through ports; the portability lint number has dropped by at least half and never grew.
- The contract tests pass on the PostgreSQL adapter and the in-memory adapter; the migration runbook exists and the round trip has been done once.

## Additional known gaps

- Part B's numbers (30-minute idle, 12-hour absolute, five failures, four-hour break-glass) are starting points, not standards; the research did not find an authoritative healthcare value.
- The OWASP ASVS 5.0 requirements were not read in full by the research; before B-5, read chapters V6 to V8 and V16 and adjust.
- The choice between local passwords and an identity provider (D2) is open; the identity-provider comparison was not researched. The ports isolate it, but the login page, password reset and account recovery differ a lot between the two.
- The DynamoDB key sketch and the MongoDB embedding choices in C3 are designs to validate against real query patterns from Phase 0.4, not tested results.
- MongoDB's multi-document transaction behaviour is taken from its documentation as summarised by the research; verify it on the version you deploy.
