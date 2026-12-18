# Phase 10 — Final Database Platform Assessment and Recommendation

> Written during the database modernisation phases and copied here unchanged except that local machine paths are replaced by placeholders. Git status, HEAD and test-count figures describe the state at that time (before the consolidated commit), not the final branch.

Date: 16 Dec 2026 · Branch `feat/admin-tabs` (PR #16 → `database`) · HEAD `cdb2b12`
Scope: assessment and decision only. **No migration was run, no infrastructure was created, no application code or schema was changed in this phase.** The only file edited outside this report is a correction to the Phase 9 report (section 6, item 7).

---

## 1. Executive summary

**Recommendation: Option 3, with guardrails. PostgreSQL 18 becomes the only database allowed to hold real patient data. SQLite stays, for local development and fast tests only.**

Why, in five points:

1. **Every protection built in Phases 1–9 that goes beyond the application code lives in PostgreSQL**, not SQLite: forced row-level security, the restricted runtime login, the owner/runtime login split, the DELETE-less production login, the audit chain's database-side enforcement, and the clinical constraints. On SQLite these either do not exist or can be removed by anyone who can open the file (section 4).
2. **The current Railway deployment runs SQLite**, so none of that protection applies to it today. That is acceptable for synthetic demo data (the README says "Synthetic data only") and is **not** acceptable for real patient data.
3. **The application already runs on both.** The same suite passes on SQLite (1292 passed, 57 skipped) and on PostgreSQL 18 (1293 passed, 56 skipped), and the restricted-login run passes 434 tests. Staying dual-dialect costs little; dropping SQLite would be a change you told me not to make.
4. **No evidence supports leaving PostgreSQL for another engine.** The schema depends on PostgreSQL features (row-level security, triggers, the write-once record trigger, advisory locks). Alternatives such as CockroachDB, YugabyteDB or MongoDB were not tested here and nothing in Phases 0–9 calls for them.
5. **Several things are not ready for production, and most are operational, not code** (section 6): backups and a restore drill, off-box audit checkpoints, key custody, real staff and tenant provisioning, and a team-lead decision on what "production" means for the current Railway service.

**Not ready today:** production go-live on PostgreSQL. Seven items block it (section 6). None needs a new database design; they need decisions, provisioning and runbooks, plus three small code or process items listed there.

---

## 2. Current database architecture (what exists, with evidence)

| Area | State | Evidence |
|---|---|---|
| **SQLite** | Default for development, tests and the current Railway deploy (`DATABASE_URL=sqlite:////data/medibytes.db`, volume at `/data`, one worker). | `README.md` "Deploy on Railway", `Dockerfile` (`--workers 1`), `config.py` |
| **PostgreSQL 18** | Full clinical schema, 12 Alembic migrations (head `0012_stored_files_objects`), CI service `postgres:18`. | alembic up/down/up passes at the end of Phase 9; `.github/workflows/ci.yml` |
| **RLS and roles** | RLS enabled and forced on every tenant table and on `tenants` (migration 0010). Owner login (`medibytes_migrator`) migrates; runtime login (`medibytes_app`) cannot bypass RLS, owns nothing, has no DELETE in production. Production refuses to start if the login is a superuser, has BYPASSRLS, owns tables, or any tenant table is not secured. | Phase 4 report; `test_phase4_rls.py` (32 tests); restricted-login run 434 passed |
| **Tenancy model** | One hospital per process: `TENANT_ID` is read from configuration at start (default `demo_hospital`), and every transaction sets `app.tenant_id` from it. The tenant is never taken from a request. Repositories (Phase 9) also name the hospital explicitly. | `db.py` (`after_begin`, `current_tenant_id`) |
| **Sign-in and sessions** | Argon2id passwords, server-side `user_sessions`, device-cookie throttling. | Phase 2 reports; `test_phase2_auth.py` |
| **Audit integrity** | Append-only triggers, per-hospital SHA-256 chain, signed checkpoints, `GET /api/audit/verify` and `python -m app.audit_verify`. | Phase 5; `test_phase5_audit.py` |
| **Performance** | N+1 removed; dashboard 10.2 s → ~1.5–1.9 s at 300 patients / 11,100 events, 2,127 → 22 statements; AI-call connection no longer held (4 concurrent requests 10.6–11.4 s → 3.4 s). | Phase 6 measurements on PG18 with RLS on |
| **File storage** | `database` (default), `filesystem` (dev/tests only), `s3`. Per-file AES-256-GCM, tenant-bound, key outside the database. Verified against SeaweedFS, **not MinIO**. | Phase 7; `test_phase7_storage.py`, `docs/file-storage.md` |
| **Repository layer** | Three areas behind repositories (intake captures, tasks and alerts, credits); about 190 of 205 query call sites still use `db.*` directly. | Phase 9 |
| **Derived layer** | Facts, concepts and views retained as a verified shadow; no screen or report reads them. | Phase 8; `derived-layer-decision.md` |
| **Process model** | One uvicorn worker, in-process background loops (`asyncio`), in-memory sign-in throttle. | `Dockerfile`, `background.py`, `services/login_limits.py` |

**Latest regression (Phase 9, 16 Dec 2026), reused here and not repeated:**

| Run | Passed | Skipped | Failed |
|---|---|---|---|
| SQLite, full suite | 1292 | 57 | 0 |
| PG18 plain, full suite | 1293 | 56 | 0 |
| PG18 clinical schema tests | 434 | 5 | 0 |
| PG18 clinical, restricted login | 434 | 5 | 0 |
| `verify.sql` | 38 PASS | | 0 FAIL |
| Coverage checks; alembic up/down/up | pass; ends at `0012` | | |

Nothing from Phases 3–9 has been run on GitHub Actions or Railway: it is all uncommitted, by the lead's instruction.

---

## 3. Platform comparison

Ratings are my assessment from the evidence above. "PG" means PostgreSQL 18 with the clinical schema and the restricted login.

| Criterion | 1. SQLite only | 2. PostgreSQL only | 3. SQLite (dev) + PostgreSQL (production) |
|---|---|---|---|
| **Security** | Weak. No RLS, no separate logins. Audit triggers exist but anyone who can open the file can drop them or replace the file. Whoever runs the app can read and write everything. | Strong, and proven by tests as a login that cannot bypass RLS. | Strong **in production**; development uses the weak model, so security tests must run on PG. |
| **Tenant isolation** | Application filters only (single hospital per file). | Database-enforced (RLS) plus explicit tenant filters. Cross-hospital read, update, move, delete and insert tested at the database level. | As option 2 in production. The isolation tests skip on SQLite. |
| **Performance and scalability** | One writer at a time; one process. Fine for a one-user demo (README says so). | Concurrent writers, pooling, indexes, replicas possible. The remaining cost is Python-side loading of a whole hospital (about 1.5 s at 300 patients, linear growth). | As option 2 in production. |
| **Deployment complexity** | Lowest: one container plus a volume. | Higher: a database service, two logins, secrets, grants after migrations. | Same as option 2 for production; development stays simple. |
| **Backup and recovery** | A file copy of one volume. No point-in-time recovery. Consistency while the app is writing needs care. | Dumps, base backups, provider snapshots, point-in-time recovery (provider-dependent). A restore drill is needed. | As option 2 for production. |
| **Operational maintenance** | Almost none, but also no monitoring or tuning tools. | Patching, backup monitoring, role grants, connection limits. | As option 2 plus keeping two dialects working. |
| **Cost** | Lowest (a volume). | A managed or self-hosted PostgreSQL service. No provider is selected here, and no prices are quoted. | As option 2 for production; dev is free. |
| **Migration effort** | None. | Moderate. The tool, schema and application already exist and are tested. Work is operations, rehearsal and reconciliation. | Same migration. Nothing to remove. |
| **Developer experience** | Best: zero setup. | Needs Docker or a local PostgreSQL. Windows needs `PYTHONUTF8=1` for the schema tools. | Good: fast default, PostgreSQL when the change touches the database. |
| **Compatibility with the app** | Yes. | Yes (suite passes). | Yes (suite passes on both). |
| **Main risk** | Real patient data on a store with none of the Phase 1–9 database protections. | Developers lose the zero-setup default. | Two dialects can drift: 57 tests skip on SQLite, and about eight files branch on the dialect. |

**Why not option 2 now.** It would remove SQLite support, which you asked me not to do, and it makes every developer run a database for every change. It is the cleaner long-term state. Revisit it once nobody needs the SQLite path.

**Why not option 1.** It cannot offer the isolation, role separation and enforced audit that the earlier phases built, so it should not hold real patient data.

**Guardrails option 3 needs:**
- The PostgreSQL job in CI is a required check. Any change that touches the database, security or audit must pass it.
- SQLite is documented as development and demo only. A team decision is needed on whether production on SQLite should be refused at start-up (section 10, D2).
- Test parity stays visible: the skip counts (57 on SQLite, 56 on PG) are reported with every regression.

**Other engines (CockroachDB, YugabyteDB, MongoDB, DynamoDB, AlloyDB).** I did not test any. The plan itself notes the vendors' compatibility claims conflict and that the MongoDB findings rest partly on sources the research did not open. The schema leans on row-level security, triggers, the write-once record trigger and advisory locks, so any alternative would need each of those proven first. There is no stated need to move (portability or a document model), so I recommend staying on PostgreSQL. Decision 22 in the plan has the same default.

---

## 4. Security and performance assessment

**Where the protection actually lives**

| Protection | PostgreSQL | SQLite |
|---|---|---|
| Row-level security, forced, per hospital | Yes (tested as the restricted login) | **No** |
| Runtime login that cannot bypass RLS, owns nothing | Yes, startup refuses otherwise | **Not applicable** |
| No DELETE/TRUNCATE for the production login | Yes (grants) | **No** (the process owns the file) |
| Audit: updates and truncates refused, deletes refused outside demo | Yes, by trigger and by grants | Trigger only; removable by anyone with the file |
| Clinical `CHECK` constraints, write-once record trigger, tenant key | Yes | Partly (ORM only) |
| Tenant prefix in file keys enforced by a constraint | Yes | No |
| Application checks (roles, patient-level access, CSRF, sessions) | Yes | Yes |

The application-level protections (sign-in, sessions, role checks, patient-level 404s) are identical on both. The database-level ones are PostgreSQL only.

**Limits that remain even on PostgreSQL (stated in earlier phases)**
- A database owner or superuser can rewrite the audit chain and recompute the hashes. Only a signed checkpoint kept off the server detects that, and nothing takes checkpoints automatically.
- `X-Patient-Id` is browser-controlled, there is no care-team confidentiality, and any signed-in user may open any registered patient (Phase 3).
- The app process holds the owner URL at start to run migrations.

**Performance.** Measured on a laptop with PG18, RLS on, 300 patients: the hospital dashboard is about 1.5–1.9 s (22 statements); `/api/insights/overview` about 2.1 s (619 statements, not fixed); the other measured routes are within noise. These are laptop numbers on one machine with the load client alongside, not production numbers. The remaining cost grows with hospital size (everything for the hospital is loaded and assembled in Python). The real fix is pagination or SQL aggregation, which changes the API and was out of scope. **I did not re-measure in this phase.**

---

## 5. Production readiness checklist

Status: **Done** = built and tested here · **Partial** = exists, with a gap · **Open** = not built or not decided.

### Database and access
| Item | Status | Notes |
|---|---|---|
| PostgreSQL 18 service provisioned | **Open** | No provider chosen or created. Needs approval. |
| Owner and runtime logins | **Partial** | `python -m app.provision_db_role medibytes_app` exists and is tested. Needs a login that can create roles (a superuser, or the migrator given CREATEROLE). Managed services often hand out a superuser-like default login; confirm what yours allows. |
| Passwords and URLs in a secret manager | **Open** | Never committed or logged. The administrator generates them. |
| Grants re-run after a migration adds a table | **Partial** | The app fails safe with "permission denied" otherwise. Needs a release step in the runbook. |
| Migrations run by the owner, not the runtime login | **Partial** | Today the app process holds `MIGRATION_DATABASE_URL` at start. Moving migrations to a release step is an open decision (D6). |
| Production start-up guards | **Done** | Refuses a superuser, BYPASSRLS or owner runtime login; refuses missing or equal secrets; refuses `STORAGE_BACKEND=filesystem`. |
| Connection pooling | **Partial** | `DATABASE_POOL_SIZE` 5 and `DATABASE_MAX_OVERFLOW` 10 are defaults, not sized to the provider's limit. No PgBouncer was evaluated. |

### Environment and secrets
`MEDIBYTES_ENV=production`, `SESSION_SECRET` and `SYSTEM_LINK_SECRET` (each at least 32 characters and different), `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `TENANT_ID`, the LLM and transcription keys, and with S3: `S3_*`, `FILE_ENCRYPTION_KEY`, `FILE_ENCRYPTION_KEY_ID`, `AUDIT_CHECKPOINT_KEY`. **Done** for validation at start-up. **Open** for where they are stored and who holds them.

### Tenant and user provisioning — **Open**
- A new database gets one tenant row from `TENANT_ID`. One process serves one hospital.
- On the first PostgreSQL start the app inserts the **four starter staff accounts** (`u_meera`, `u_arjun`, `u_kiran`, `u_anita`) and the system actors, in any environment. I found no API or screen to create, rename or deactivate staff, and no production provisioning tool. Passwords are set with `python -m app.set_password <id>`. So a real hospital's staff list has no supported path today. I did not invent accounts, passwords or tenant mappings.
- A production database starts empty (no demo seed), and each hospital registers its own patients.

### Backups and recovery — **Open**
- Database: scheduled backups, retention, and a **tested restore** into a separate database. The retention period and recovery targets are not defined (D8).
- Audit: signed checkpoints taken at least daily and stored off the server, with the checkpoint key held separately. The tooling exists (`audit_verify`); nothing schedules it or stores the output.
- Files, if the S3 backend is used: a private, versioned bucket with scoped credentials; the bucket backed up or replicated; `FILE_ENCRYPTION_KEY` and any previous keys backed up **separately from both the database and the bucket**. Files cannot be read without the key.
- A restore drill that rebuilds database, bucket and key together, then runs the audit verifier and a sample file read.

### Migration — **Partial**
`tools/migrate_sqlite.py` copies a read-only SQLite snapshot into an empty clinical schema in one transaction, refuses a non-empty target, writes a report, and is covered by tests in `test_clinical_db_review.py`. It moves database-stored files only (it refuses object-storage rows). **Not verified in this phase:** how it carries audit entries and sessions, and whether row counts reconcile on a realistic SQLite file. Both belong in a rehearsal (section 8).

### Monitoring and recovery — **Open**
`/api/health` exists (Railway health check). Needed: database-level alerts (connections, disk, replication/backup freshness, slow statements; the test container logs statements over 200 ms), an audit-verify schedule with an alert on failure, error alerting, and a written recovery runbook.

### Railway constraints
The following comes from this repository and general knowledge of Railway, and **I did not test anything on Railway**. Confirm against Railway's current documentation before relying on it.
- The current service is one container, one worker, one replica, with a volume at `/data` for the SQLite file. A volume belongs to one service instance, so that design cannot scale out, and a redeploy interrupts service.
- **PostgreSQL RLS does not protect the current deployment**, because it uses SQLite. Switching the service to PostgreSQL is a configuration and provisioning change, plus everything in this checklist.
- The one-worker limit applies to PostgreSQL as well until the in-memory sign-in throttle and the in-process background loops move to shared state (section 6, R10).
- The `Dockerfile` runs one uvicorn worker and the health check allows 120 s; the migration step at start-up must fit inside it.
- Role creation and grants need a one-off shell step with an owner-level login.

---

## 6. Remaining technical risks

Severity: **High** = could expose patient data or lose data · **Medium** = degrades safety or operations · **Low** = cleanliness or scale.
"Blocks production" means production on PostgreSQL with real patient data.

| # | Risk | Severity | Blocks production? | Detail and what I verified |
|---|---|---|---|---|
| R1 | **Production service runs SQLite** | High | **Yes, for real patient data.** No for synthetic demo data. | RLS, role separation and DB-enforced audit do not apply. The README's Railway recipe sets `MEDIBYTES_ENV=production` with SQLite, and start-up does not refuse it (checked `startup_problems`). A "production" label on SQLite is misleading. |
| R2 | **No supported production staff, user or tenant provisioning** | High | **Yes** | See section 5. First start seeds four demo-named starter accounts; no staff-management route exists (grep of `app/routes`); one hospital per process. |
| R3 | **No backup, restore drill or audit-checkpoint storage** | High | **Yes** | Section 5. Without off-box checkpoints a database owner can rewrite the audit chain undetected. |
| R4 | **Encryption-key custody and rotation** | Medium (High if S3 is used) | **Yes if S3 files are used; no for database-stored files** | Rotation can read old files (`FILE_ENCRYPTION_PREVIOUS_KEYS`), but there is no re-encryption tool. Losing the key makes files unreadable, and there is no recovery. Needs a backed-up, separately held key and a restore test. |
| R5 | **S3 verified only against SeaweedFS, not MinIO or any chosen provider** | Medium | Yes, if S3 is used | Run the S3 tests against the chosen store first. |
| R6 | **Unscoped deletes in `seed.py`** | Medium | **No**, with the conditions below | **Correction to what I told you after Phase 9:** the `transcription_jobs` and `intake_captures` deletes **are** tenant-scoped now (they moved into `IntakeCaptureRepository`, with the test that proves it as a superuser). What remains in `seed.py` is different: the demo reset runs `delete(model)` with no `where` (lines ~55–57), and the purge helpers run `delete(table).where(patient_id IN …)` with no tenant filter (lines ~691 and ~786). They depend on RLS. They run only when `login_can_delete` is true, which the production login is not. So they cannot run in production, but a superuser or demo login pointed at a database that also holds a real hospital would act on every hospital's rows. Fix before any shared database (small, mechanical, add a tenant filter and a test). I did not change it, as instructed. |
| R7 | **Orphaned encrypted objects** | Low–Medium | No | A crash between the object write and the commit, or two writers racing, leaves an unreferenced object. No sweep exists. Costs storage; no leak (objects are private and encrypted). |
| R8 | **Files held in memory, not streamed** | Low–Medium | No at one-hospital scale | 12 MB document and 25 MB audio limits. Memory per concurrent upload is about the file size (or more). Needs streaming before large files or high concurrency. |
| R9 | **Remaining SQLAlchemy and dialect coupling** | Low | No | About 190 of 205 call sites still use `db.*`; dialect branches in `audit_chain`, `file_store`, `seed`, `identity`, `labs`, `hospital` and `platform`. The repository layer is not a portability guarantee. Portability is proven only for SQLite and PG18. |
| R10 | **One-process design** | Medium | Not for first go-live; yes for scaling out | In-memory sign-in throttle (the cooldown would not be shared across workers or replicas), in-process `asyncio` loops (they would run twice with two replicas), and a SQLite-friendly single worker. |
| R11 | **Phase 8 derived layer is a shadow** | Low | No | Facts load once and go stale. The test and `derived-layer-decision.md` forbid reading them for any screen or report. Option B needs a named first consumer. |
| R12 | **Clinical access limits (Phase 3)** | High for clinical go-live, not a database issue | A clinical sign-off item | `X-Patient-Id` is browser-controlled; any signed-in user may open any registered patient; no care-team confidentiality. |
| R13 | **Grants must be re-run after each migration that adds a table** | Medium | No, with a runbook step | Fails closed. |
| R14 | **Audit limits** | Medium | Only R3 blocks | Whole-chain verify is unpaged and slow on a very large trail; a chain write holds a per-hospital lock until commit; a rare JSON number round-trip could change a hash (none seen). |
| R15 | **Dashboard cost grows with hospital size** (~1.5 s at 300 patients; `/insights/overview` 619 statements) | Low–Medium | No | Needs pagination or SQL aggregation (API change). |
| R16 | **None of Phases 3–9 has run in GitHub Actions** | Medium | Blocks merge confidence, not the platform choice | Everything is uncommitted; CI changes were validated locally only. |

**Blockers (7):** R1, R2, R3, plus R4 and R5 if S3 is used, R12 as a clinical sign-off, and R16 before merge. R6 should be fixed before any shared database but does not block.

---

## 7. Recommended platform

**PostgreSQL 18 is the production database. SQLite stays supported for local development, demos with synthetic data, and fast tests. Real patient data goes only on PostgreSQL with the restricted runtime login.**

- Hosting: **no provider is selected.** The choice (the same platform as the app, another managed PostgreSQL provider, or self-hosted) needs your approval, with cost, region, backup features and the ability to create the restricted roles as the criteria.
- Files: start with `STORAGE_BACKEND=database` (the default, already tested). Move to S3-compatible storage only after the provider is chosen, the S3 tests pass against it, and the key custody in R4 is in place.
- Engines other than PostgreSQL: not recommended, not tested.

---

## 8. Proposed migration sequence

For approval. **Nothing here has been run.** Every step uses synthetic data until a production decision is made.

0. **Approvals** (section 10): hosting, scope of "production", backup targets, staff provisioning, key custody.
1. **Commit, push and merge** Phases 3–9 together (as you instructed), and get the required GitHub Actions run green, including the PG18 job. Separate step; not part of this phase.
2. **Provision a staging PostgreSQL 18** (an empty database, a separate owner and runtime login, secrets in a secret manager).
3. **First start on staging** with `MEDIBYTES_ENV=production`. Confirm the start-up guards pass, provision the runtime role, re-run grants, check that `verify.sql`-style checks, the RLS check and `audit_verify` pass.
4. **Rehearse the data move.** Take a copy of the SQLite volume (never the live file) and run `tools/migrate_sqlite.py` into staging. Reconcile: per-table row counts, the migration report, file hashes, the audit chain verify, and a sample of records compared through the API. Record anything that does not match. (If the SQLite data is only synthetic demo data, the move can be skipped and the target can start empty or with the demo seed on a demo database.)
5. **Backup and restore drill** on staging: back up, restore into a new database, run the verifier, open sample records, take and store a signed audit checkpoint off-box.
6. **Provision real staff and the tenant** by an approved procedure (D4). Set passwords with `app.set_password`, never in chat or a file.
7. **Decide the file backend** (database or S3). If S3, run the S3 tests against the provider, create the bucket and the key, back the key up separately, and restore-test.
8. **Cut-over window** (only after steps 2–7 pass): freeze writes, take a final SQLite snapshot, migrate, reconcile, switch `DATABASE_URL` and `MIGRATION_DATABASE_URL`, run smoke tests per role (Admin, Senior, Junior, Nurse), confirm `/api/health`.
9. **Watch** for a defined period (alerts, audit verify, backup freshness). The SQLite volume is **kept untouched**.
10. **Decommission** the SQLite production deployment only after a separate approval.

**Data validation and reconciliation requirements:** row counts per table equal; the migration report has no unexplained skips; every file's hash matches; the audit chain verifies on the target; a clinical sample (patients, timelines, documents, drafts, tasks, alerts, credits) matches field by field; legacy audit entries are accounted for; sessions are not trusted across the move (re-sign-in).

---

## 9. Rollback and recovery strategy

- **Before cut-over:** nothing is changed on the SQLite side (the tool reads a read-only snapshot and refuses a non-empty target). Rollback is to point the service back at the SQLite file.
- **After cut-over:** writes made on PostgreSQL are **not** replayed into SQLite. Rolling back then means losing those writes, or exporting them by hand. So the window is short, the go/no-go decision is made before reopening writes, and the SQLite volume is kept intact.
- **Recovery:** database restore from backup or provider point-in-time recovery into a **new** database, then switch the URLs; `audit_verify` and a sample read before reopening; restore the bucket and key together if S3 is in use. **Recovery objectives (how much data loss and downtime are acceptable) are not defined** (D8).
- **Never** point a demo or superuser login at the production database. The demo reset and purges exist for demo databases only.
- **Expected operational risks:** a missed grant after a migration (fails closed); a lost file-encryption key (files unrecoverable); stale or missing audit checkpoints (undetected tampering by an owner); connection limits hit with the default pool; the one-worker limit under load; a long transaction holding the audit lock.

---

## 10. Decisions requiring team lead approval

| # | Decision | My recommendation |
|---|---|---|
| D1 | **Platform:** PostgreSQL 18 for production, SQLite for development only | Approve (option 3) |
| D2 | **Should `MEDIBYTES_ENV=production` refuse SQLite** (a small start-up guard, not added)? And what the current Railway service is called: demo or production | Refuse SQLite in production; call the current service a synthetic-data demo |
| D3 | **Hosting provider and region** for PostgreSQL (and for any object store) | Compare at least two on cost, backup/PITR, role creation and region. Do not choose until approved |
| D4 | **Staff and tenant provisioning:** who creates the real staff accounts, with what tool, and what happens to the four starter accounts | Build or approve a small provisioning procedure before go-live |
| D5 | **File backend** for production: database or S3-compatible | Start on the database backend; add S3 only with a tested provider and key custody |
| D6 | **Migrations as a separate release step** so the running app never holds the owner URL | Yes |
| D7 | **Audit checkpoints:** frequency, storage location, who holds `AUDIT_CHECKPOINT_KEY` | Daily, off-box, key held by a different person from the database administrator |
| D8 | **Backup retention and recovery objectives** (data loss and downtime) | Set before provisioning; test the restore quarterly |
| D9 | **Fix the unscoped `seed.py` deletes** (R6) as a small follow-up, with a test | Yes, before any shared database |
| D10 | **Is the single-process limit acceptable for the first go-live**, and when to move the sign-in throttle and background loops to shared state | Acceptable for one hospital; plan it before a second replica |
| D11 | **Clinical access model** (R12): sign off the current limits or schedule care-team confidentiality | Clinical lead's decision; not a database item |
| D12 | **Whether to proceed past this phase** (commit, CI run, merge, staging) | Commit and CI first |

---

## 11. Confirmation: no production migration or destructive change

- No production, staging or Railway system was touched, and no infrastructure was created. No provider was selected.
- No database was migrated, no data changed or deleted. SQLite support was not removed or altered.
- No application code, schema, migration, test, `.env`, upload or database file was changed in this phase.
- The Docker test container `medibytes-pg18-test` was not used for this phase. Its scratch databases from Phase 9 were already dropped.
- The only file edited outside this report was `PHASE-9-IMPLEMENTATION-REPORT.md`, to correct one statement (its remaining-coupling section said the `transcription_jobs` purge still lived in `seed.py`; it is in the tenant-scoped repository, and the real remaining unscoped deletes are R6 above).
- Not done in this phase: no new measurements, no new test run (Phase 9's regression is reused), no test on Railway, none on MinIO or any non-PostgreSQL engine.

## 12. Git status

Checked after this report was written:
- Branch `feat/admin-tabs`; HEAD `cdb2b12`, equal to `origin/feat/admin-tabs`.
- 71 paths in the working tree: 47 modified and 24 untracked (Phases 3–9 together). **Nothing staged** (0 files), no stashes.
- Nothing was committed, pushed, merged, reset, rebased or discarded. PR #16 is unchanged. No new branch or PR.
- `backend/.env`, uploads, databases and `audit/` were not touched.
