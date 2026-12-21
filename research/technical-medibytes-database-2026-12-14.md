# MediBytes database: data flow, auth, portability, security, latency

> **Assumptions:** type = technical. Scope = this repository at commit `fc117a5` (branch `fix/medibytes-v1-transcription`, same code as `database`). Goal = (1) how data flows through every feature, (2) how authentication and authorization work, (3) how easily the data layer moves to MongoDB or another database, (4) security and modernisation, (5) latency and optimisation. Date: 2026-12-14. Nothing was run: there is no PostgreSQL on this machine, so every latency figure below is either quoted from the repo's own documents or reasoned from the code, and is labelled as such. External sources were read by three research sub-agents from search results and some pages; confidence tags follow the source (P = primary, E = established, L = low).

## 1. Executive summary

The database is a well-designed PostgreSQL schema that is only about half in use. The migrations define 40 tables and 16 views. The application maps 23 tables to ORM models. The 8 derived "fact" tables, the concept tables, and all 16 views are never referenced by the running application code (grep found no references to the fact tables or the views in `backend/app` or `backend/tools`). The documented sub-100 ms timings were measured on those unused structures. What the live app does today is read and write `timeline_events`, `drafts` and the workflow tables through the ORM, with filtering done in Python.

Authentication does not exist. Identity is the `X-User-Id` request header, and when the header is absent the app acts as the Admin user (`set_context` falls back to `u_meera`). Authorization (a role-to-action table checked by `require()`) is real and consistent, but it protects nothing until identity is verified. The database layer is, by contrast, the strongest part: forced row-level security by tenant, a write-once trigger on clinical events, an audit-table trigger that is append-only only for tenants marked `production` (the app always seeds its tenant as `demo`, so it never fires today), and `CHECK` constraints on keys and hashes.

For migration, the schema is more portable than it looks in one respect and less in another. The clinical record is an immutable event log with a JSON payload, which maps naturally to documents, and the fact tables are derived and rebuildable, so they need not be migrated at all. The portability cost is that the strongest guarantees (foreign keys, triggers, RLS, `CHECK`, views) live in the database engine, and a document database would need them rebuilt in application code.

## 2. What exists versus what is used

The Alembic revisions `0001`–`0008` (raw SQL files executed through psycopg) create these groups:

| Group | Tables | ORM-mapped | Used by app code |
|---|---|---|---|
| Tenancy and identity | `tenants`, `users` | `users` only | yes (`tenants` seeded by raw SQL in `db.init_db`) |
| Core record | `patients`, `encounters`, `documents`, `timeline_events`, `drafts`, `stored_files` | all | yes |
| Notes and claims | `notes`, `note_claims` | none | not traced; no ORM model |
| Derived facts | `allergy_facts`, `medication_facts`, `condition_facts`, `observation_facts`, `procedure_facts`, `order_facts`, `instruction_facts`, `consent_facts` | none | **no references found** |
| Vocabulary | `concepts`, `concept_aliases`, `concept_relations` | none | no ORM model |
| Rules | `contradiction_rules`, `findings` | none | not traced |
| Workflows | `tasks`, `alerts`, `investigation_requests`, `referrals`, `document_requests`, `f06_reconciliation_decisions` | all | yes |
| Billing and platform | `tariff_items`, `bill_line_items`, `claim_reviews`, `credit_account`, `credit_ledger`, `intake_captures`, `transcription_jobs`, `llm_calls`, `audit_entries`, `integration_syncs`, `outbound_messages` | all except `intake_captures` | yes (`intake_captures` is written by raw SQL in `routes/platform.py`) |

Counts: 40 tables in SQL, 23 ORM models. The 17 unmapped tables are `tenants`, `intake_captures`, and the 15 in the rows above that read "none". The word-match counts for `notes` and `findings` in app code are inflated by ordinary English use, so for `notes`, `note_claims` and `findings` the accurate statement is "no ORM model; I did not trace raw writes". The repo's own implementation plan says the fact projector (milestone M1) is "Phase 2" and not built, which agrees with what grep shows.

The 16 views are `current_allergies`, `current_consents`, `current_medication_orders`, `open_medication_plan_actions`, `latest_observations`, `discharge_pending`, `discharge_medication_changes`, `discharge_diagnoses`, `open_requests`, and seven `rule_*` views. All are created `WITH (security_invoker = true)`, so they run with the caller's row-level security rather than the view owner's.

## 3. Database flow by feature

### 3.1 The one write path

Every clinical feature follows the same shape. The browser sends a request with identity headers. `identity_middleware` (`main.py`) stores the user and patient in a per-request context. A route dependency `require(action)` checks the role. The route opens a session from `get_db()`. When the first statement starts a transaction, an `after_begin` hook runs `SELECT set_config('app.tenant_id', ..., true)` so row-level security sees the tenant. Services then write rows. The commit is the unit of atomicity.

```
Browser ──X-User-Id, X-Patient-Id──▶ identity_middleware (contextvars)
   └▶ require(action) ──403 if role not allowed
       └▶ route ──Depends(get_db)──▶ Session (TenantSession)
            ├ after_begin: set_config('app.tenant_id', tenant, true)   ← RLS key
            ├ AI features:  LLMCall row ─▶ Draft(status=draft_ready, content jsonb)
            │                 └ human edits ─▶ human_edited ─▶ approve (consent, allergies, alerts gates)
            │                                    └ add_event(TimelineEvent, status=approved) + add_audit(AuditEntry)
            │                                    └ store rendered note ─▶ stored_files (bytea) + Document row
            ├ Workflow:     Task / Alert / Referral / InvestigationRequest / DocumentRequest rows
            ├ Billing:      BillLineItem, ClaimReview, credit_ledger
            └ Integrations: OutboundMessage (outbox), IntegrationSync, TranscriptionJob
```

Two design rules visible in the schema carry most of the clinical meaning. A signed note is a `timeline_events` row with `status='approved'`; a correction creates a new event and flips the old one to `superseded` (the only update the write-once trigger allows). A draft cannot be `approved` without a `committed_event_id` (a `CHECK`), so an unsigned AI draft can never masquerade as a record.

### 3.2 Feature map

The feature list comes from the test files (`test_f01_consult` … `test_f16_timeline`). The table-to-route mapping is taken from which models each route module imports; I did not trace every handler, so treat it as the primary footprint, not an exhaustive list.

| Feature | Route module(s) | Main tables written | Files |
|---|---|---|---|
| F1 consult note, F2 admission note, F3 round/nursing chart, F4 progress note | `notes`, `drafts`, `progress_notes`, `progress` | `llm_calls`, `drafts`, `timeline_events`, `audit_entries`, `documents` | rendered note HTML in `stored_files` |
| F5 alerts, review of labs | `alerts`, `labs` | `alerts`, `timeline_events` | none |
| F6 medicines reconciliation | `medications` | `f06_reconciliation_decisions`, events | none |
| F7 ICU readings | `icu` | `timeline_events` (readings), `encounters` | none |
| F8 documents and OCR | `documents`, `document_requests` | `documents`, `document_requests`, `stored_files`, events | scans, PDFs |
| F9 discharge | `discharge` | `drafts`, `timeline_events`, `patients` | printed summary |
| F10 investigations | `investigations` | `investigation_requests` | none |
| F11 referrals | `referrals` | `referrals`, `drafts` | referral form |
| F12 claims, F13 leakage | `revenue` | `claim_reviews`, `bill_line_items`, `tariff_items` | none |
| F14 dashboard | `hospital` | reads across `patients`, `tasks`, `alerts`, `drafts`, `llm_calls`; also audit list and demo reset | none |
| F15 tasks | `tasks` | `tasks` | none |
| F16 timeline | `meta` | reads `timeline_events` | none |
| Registration, intake, transcription | `platform`, `integration` | `patients`, `encounters`, `intake_captures`, `transcription_jobs`, `credit_*`, `outbound_messages`, `integration_syncs` | audio and documents in `stored_files` |

100 route decorators across 20 route modules; 39 route files use `Depends(get_db)`.

### 3.3 Files

Since commit `0799ea0` all uploads are `bytea` rows in `stored_files`, keyed by the old relative path, with a SHA-256 and a `size_bytes = octet_length(content)` check. Writes join the caller's transaction, so a file and the row that points to it commit or roll back together. That is an integrity gain. It has costs discussed in sections 6 and 8.

## 4. Authentication and authorization

### 4.1 As built

Identity comes from two request headers. `X-User-Id` must name a user in the in-process directory (loaded from the `users` table at startup) or the request gets a 400; an absent header selects the default user `u_meera`, the Admin. `X-System-Id: sys_hms` identifies the hospital integration on the ingest routes, and it is a fixed public identifier, not a secret. The frontend stores the chosen user in `localStorage` and a "Sign in as" dropdown sets the header (`Chrome.tsx`). The `users` table already has `email` (unique per tenant, case-insensitive) and `password_hash`, but no code reads `password_hash`.

Authorization is a dictionary `PERMISSIONS: action → set of roles`, checked by the `require(action)` dependency. The Admin role (`doctor`) holds nearly every action; nurses and junior doctors hold only `transcribe_voice` and `work_task`. Object-level checks exist on documents and events (`require_browsable_patient`, `_get_document`) but, according to the repo's own security assessment, not on drafts, alerts, referrals, tasks or discharge print.

### 4.2 Findings

According to `docs/security/Security-Assessment.md` (a read-only review that states nothing was run), the app fails OWASP ASVS Level 1 because there is no authentication, and it lists identity spoofing, an unguarded `POST /api/demo/reset`, stored XSS through client-supplied upload content types, and patient-ownership gaps on several record types. This report adds one code-verified point the assessment does not state: with no header at all, the caller is the Admin, so the default is fail-open rather than fail-closed. The tenant is also not a per-request value: `settings.tenant_id` comes from the environment, so row-level security today isolates one configured tenant per process, not per caller.

One conflict, resolved by reading the trigger. The assessment says the audit trail is "editable". Migration `0005` creates `trg_audit_append_only`, but the function refuses `UPDATE`/`DELETE` only when the row's tenant has `environment = 'production'`. `db.init_db` inserts the tenant with `environment = 'demo'` and nothing in the app sets `production`, so in the deployed configuration audit rows can be updated and deleted, and `POST /api/demo/reset` deletes them (`seed._clear` runs `delete(AuditEntry)`). The assessment is right; the trigger protects nothing until a tenant is switched to `production`. `reset_demo` has no production guard either, although the implementation plan says it should refuse one.

### 4.3 Target design

The following are recommendations, ranked in section 8's roadmap. The sources are in section 10.

- **Verify identity once, server-side.** For a browser app the IETF "OAuth 2.0 for Browser-Based Apps" draft describes a backend-for-frontend (BFF) pattern, and notes a same-domain frontend and API may not need OAuth at all [P, section 6.1 not read by the sub-agent; its RFC/draft status was inconsistent across pages]. A server session in an `HttpOnly`, `Secure`, `SameSite` cookie plus OIDC to a hospital identity provider is the conventional fit. No primary source was found comparing cookie sessions with JWT, so this is judgement, not a cited result.
- **Local passwords as a fallback only.** The `password_hash` column is ready. OWASP's Password Storage Cheat Sheet lists Argon2id configurations of equal strength, for example m = 19 456 KiB, t = 2, p = 1, or m = 47 104 KiB, t = 1, p = 1, and says to benchmark and choose by CPU versus memory [P].
- **Take the user and the tenant from the session, never from a header.** Replace the middleware's header read with the verified session, keep the fail-closed default (no session, no data), and give the system actor a real credential (a shared secret or mutual TLS), not a fixed id.
- **Push the user into the database too.** The existing `after_begin` hook already runs `set_config` for the tenant. Adding `app.user_id` there lets triggers and RLS policies see the actor. PostgreSQL documents that `set_config(..., true)` is transaction-local [P]. Two single-author reports warn the value can read back as an empty string and that it must be its own first statement, so wrap reads in `NULLIF(current_setting('app.user_id', true), '')` [L].
- **Make audit rows attributable.** `audit_entries` stores a display name. Store `user_id`, request id and client IP, revoke `UPDATE`/`DELETE` from the application role, and add a per-row hash. A hash chain alone is defeated by an attacker who recomputes later hashes, so export the chain head periodically to write-once storage; S3 Object Lock in compliance mode cannot be shortened even by the root user [P], and the chain-plus-anchor design is described in one low-tier source [L].
- **Re-authenticate at signing.** The assessment notes the signer name is taken from the request body (`approved_by`). Use `acting_name()` and require a step-up (PIN or passkey) for approvals.

## 5. Security of the data layer

**Strong now.** Forced row-level security on every table with a `tenant_id` (migration `0006`, plus `stored_files` in `0008`); a write-once trigger on `timeline_events` using `pg_current_xact_id()`; an audit trigger that is append-only only for `production` tenants (see 4.2); `CHECK` constraints on id shape, SHA-256 format, path safety (no `..`, no absolute paths), enumerated statuses; composite foreign keys that make a child row's patient match its parent's; `security_invoker` views; parameterised ORM queries; an advisory lock so concurrent workers do not run migrations twice.

**Unverified or weak.**

1. *RLS only binds if the application role is not a superuser and not `BYPASSRLS`.* `FORCE ROW LEVEL SECURITY` covers the table owner but not superusers. The implementation plan says the app must connect as a non-owner role, and I found no code or config that checks or creates such a role. Whether production meets this is unverified.
2. *No encryption at rest at the application layer.* PHI and files are plain `bytea` and `text`. This is the assessment's finding A04. Disk or managed-service encryption would cover it; none is configured in this repo.
3. *TLS to the database is not enforced in code.* The connection string is taken from `DATABASE_URL` as given.
4. *Audit gaps*: names not ids, no read auditing, discussed in 4.2.
5. *Files in the database widen the blast radius.* A SQL-level leak now includes every scan and recording, and backups grow with them.
6. *Retention and consent.* There is no retention or deletion mechanism in the schema. India's DPDP Rules 2025 were notified in November 2025; reporting says the rules covering notice, security safeguards, breach intimation and retention apply after 18 months, about 13 May 2027, while the SPDI Rules 2011 (which classify medical records as sensitive data and require consent and purpose limits) stay in force until then [E: yourstory, scconline, bakerbotts, taxmann]. The sub-agent could not confirm the exact breach-notification and retention periods from primary text, so check Rules 6 and 7 of the Gazette text before relying on any number. ABDM's Health Data Management Policy (14 Dec 2020) is the other applicable instrument; its breach and retention clauses were not verified. If HIPAA applies, encryption at rest is currently "addressable", not required, and the January 2025 proposal to make it mandatory has not been finalised, with final action projected for July 2027 [P/E; newest source August 2026]. This is not legal advice.

## 6. Portability: moving to MongoDB or another database

### 6.1 How coupled is the code?

57 of 107 Python files import SQLAlchemy and there are about 185 `db.query`/`select`/`execute` call sites, spread across routes and services rather than behind one repository layer. Only a few places are dialect-specific, and they are concentrated in `db.py`: `JSONB` and `ARRAY` types with SQLite variants, a `ClinicalDateTime` type decorator, a class attribute that adds `tenant_id` as part of a composite primary key only when the URL starts with `postgresql+psycopg://`, a `TenantSession.get` shim that supplies the tenant half of the key, and raw-SQL helpers in `db_migrations.py` that call the psycopg driver directly. The app already runs on two engines (SQLite and PostgreSQL), which proves the ORM layer tolerates a change of relational engine. It does not prove it tolerates a change of data model.

### 6.2 What maps cleanly, and what does not

| Schema feature | Document-database equivalent | Effort |
|---|---|---|
| `timeline_events` (immutable, `payload jsonb`) | One document per event; this is the natural fit | low |
| Derived fact tables | Do not migrate; rebuild from events (the schema's own comment says they are "rebuildable") | none |
| Composite key `(tenant_id, id)` | `tenant_id` field plus a unique compound index, or `_id` embedding both | low |
| Per-patient tables (tasks, alerts, referrals) | Separate collections referencing `patient_id`, or embedded for bounded lists | medium |
| `drafts.content`, `llm_calls.*_json` | Embedded documents | low |
| Foreign keys, `CHECK` constraints | Per-document `$jsonSchema` validation only; cross-document references must be enforced by application code | high |
| Write-once and append-only triggers | Must be reimplemented in the application and in database permissions | high |
| Row-level security | No engine equivalent found by the research; enforce via tenant-scoped repository methods | high |
| 16 SQL views | MongoDB views are read-only and computed on demand from an aggregation pipeline [P]; the rule views would be rewritten | high |
| Full-text `tsvector` GIN index | Atlas Search or a text index | medium |
| `bytea` files | GridFS is for files over the 16 MiB BSON limit and does not support multi-document transactions [P]; every file here is under that limit (audio 25 MB is the exception) | medium |
| `outbound_messages` outbox | Keep as is; change streams or the outbox pattern carry it | low |

MongoDB's own guidance is to embed data that is read together and to reference data that grows without bound, within a 16 MB document limit [P]. Its migration blog warns against copying a flat relational layout one-to-one [P, vendor blog]. Multi-document transactions require a replica set, default to a one-minute limit, and fail on concurrent writes to the same document [P]. The free Relational Migrator reads PostgreSQL and can generate a recommended schema or a 1:1 mapping [P]; one docs page says it only does snapshots while others describe continuous sync, so check the current docs.

The sub-agent found no MongoDB source on the absence of foreign keys, triggers, RLS and `CHECK` constraints. That absence is my understanding of the product, not a cited result; verify before committing.

### 6.3 Evidence from healthcare systems

Mainstream open-source FHIR servers are relational or PostgreSQL-based: Medplum keeps one table per resource type with search-index tables and stores binary files in S3, Azure Blob or GCS rather than the database [P]; Aidbox stores each resource as a JSONB column [P]; HAPI FHIR JPA is built on Hibernate and a relational database, and forum posts say MongoDB is unsupported [L]. This suggests that a JSON payload plus relational indexes is the dominant production pattern, and that moving to MongoDB is plausible but not the path these projects chose. MongoDB markets a FHIR API [L, vendor, not read].

### 6.4 Alternatives

If the real aim is "not tied to one PostgreSQL host" rather than "documents", staying relational is cheaper: AlloyDB is a PostgreSQL-compatible managed service [P]; CockroachDB and YugabyteDB are PostgreSQL-protocol distributed databases whose vendors each rate their own compatibility favourably and the other's lower, so test the `xid8`, trigger and RLS features before assuming they work [L, vendor claims in conflict]. DynamoDB requires designing from access patterns with no joins [P] and would be the largest rewrite.

### 6.5 Making the migration easy: practical steps

1. **Treat events and documents as the system of record; treat everything derived as disposable.** This is already the design. Do not build more dependencies on the fact tables before deciding.
2. **Introduce a repository layer** for the six core aggregates (patient, encounter, event, draft, task/alert, document) so routes stop calling `db.query` directly. 185 call sites is a one-time refactor, not a rewrite. No source supports a specific pattern; this is standard engineering practice.
3. **Move invariants into application code and keep the triggers as a second line.** Write-once events, append-only audit, approval gates and "child matches parent's patient" should be enforced in the service layer first. The database then repeats the check on PostgreSQL, and a document store gets the same behaviour without the triggers.
4. **Replace PostgreSQL-only types where cheap**: `xid8` (used by the write-once trigger) and `varchar[]` could become JSON arrays; keep `jsonb` since it maps directly.
5. **Put files in object storage** with the key and SHA-256 in the database. Medplum does this; the sub-agent found no source that recommends it outright, so this is an inference from the Medplum design and the GridFS limits.
6. **Use the outbox plus change-data-capture for a staged cut-over.** Debezium's outbox router does not support its MongoDB connector, which has a separate outbox transform [P]; the Red Hat article supports outbox over dual writes [E].
7. **Decide the unused tables first.** Either build the projector and make the fact tables real, or drop migrations `0003` and the fact views from the baseline. Today they add migration surface with no reader.

## 7. Latency and optimisation

### 7.1 What was measured, and what was not

The repo's design document (section 14.2) reports timings from `scale_check.sql`, which clones the seeded patient 20 000 times (760 038 events, 1 000 050 facts, 340 017 claims): all six contradiction rules 27–61 ms, discharge medicine changes 1–3 ms (a first version took 3.3 s until a `FULL JOIN` was rewritten), discharge pending 3–7 ms, claim full-text search 4–28 ms, and per-patient queries overall 1–61 ms. Hardware, PostgreSQL version and cache state are not given in the lines I read. These are the authors' own figures and I could not reproduce them.

Two caveats matter more than the numbers. First, the timed queries run against the fact tables and views that the application does not call. Second, the design document describes the current readers as filtering in Python over `list_events(limit=1000)`, with the dashboard doing "4 full scans plus one loop per patient" and the discharge summary keeping only the 120 newest events. The latency users experience today is therefore the latency of those Python paths, and nobody has recorded it. I did not measure it. Docker is installed here, so a throwaway PostgreSQL 18 container could produce real numbers; that takes time and disk, so I would want your go-ahead first.

### 7.2 Where time is probably going (reasoned from code, not measured)

1. **Extra round trip per transaction.** Every transaction begins with `set_config('app.tenant_id', ...)`, a separate statement. It is cheap, but it doubles the minimum round trips of a one-query request.
2. **`pool_pre_ping=True`** adds a liveness check on each connection checkout. It protects against dead connections and costs one round trip per checkout.
3. **Small default pool.** 5 connections plus 10 overflow with a 30-second wait. A burst of slow requests (LLM calls hold a session while waiting, if the session is open across the call) can exhaust it. Whether sessions are held across LLM calls was not traced.
4. **`file_store.put` reads before it writes.** It calls `db.get(StoredFile, key)`, which loads the whole `content` column of an existing row, then overwrites it. Re-saving a 12–25 MB file costs a full read and a full write. `file_store.get` also materialises the entire file in memory.
5. **Hex over the wire.** The capture tool exports bytea as hex (commit `fc117a5`). Whether normal psycopg 3 traffic uses text or binary for `bytea` is unverified (see 7.3); if text, a 25 MB recording crosses the wire as about 50 MB in each direction.
6. **Python-side filtering and N+1.** The dashboard and timeline readers as described in the repo's design document. These are the likeliest user-visible latency, and the planned fix (reading from the views) depends on building the projector first.
7. **Index coverage looks sound for the paths that exist.** Every index leads with `tenant_id`, which matches the RLS predicate, and there are partial indexes for open work (`ix_alerts_open`, `ix_obs_unreviewed`, `ix_outbound_due`, `uq_drafts_idem`).

### 7.3 What the PostgreSQL documentation says about these costs

**RLS.** PostgreSQL's documentation says superusers and `BYPASSRLS` roles always bypass row security, and table owners bypass it unless `FORCE ROW LEVEL SECURITY` is set, so the runtime role must be neither owner nor superuser and should differ from the migration role [P: postgresql.org/docs/current/ddl-rowsecurity.html]. It calls policies that look only at the current row "the simplest and best-performing case"; this schema's policy (`tenant_id = current_setting('app.tenant_id', true)`) is of that kind, and every index leads with `tenant_id`. Supabase's guide recommends wrapping such calls as `(select current_setting(...))` so PostgreSQL evaluates them once per statement instead of per row [E]; no official PostgreSQL page documents that trick and the Supabase page gives no numbers, so test it with `EXPLAIN (ANALYZE, BUFFERS)` before adopting it. Views run the owner's policies unless `security_invoker = true`, which all 16 views here set [P; the option needs PostgreSQL 15 or later per Supabase, and the CREATE VIEW page did not state the version].

**Connection pooling.** SQLAlchemy's QueuePool defaults are 5, 10 and 30 s, matching this app's settings [P]. The PostgreSQL wiki gives `connections = cores × 2 + spindles` as a starting point and says nothing is proven for SSDs [P]; HikariCP's guide repeats it and quotes an Oracle demonstration where cutting a pool from 2 048 to 96 connections moved response time from about 100 ms to about 2 ms, on old hardware and a different database, so the figure illustrates the direction only [E]. Total connections are workers × 15 and must stay under `max_connections`; that is arithmetic, not a cited rule. For PgBouncer, its feature table marks `SET`/`RESET` as unsupported in transaction mode and lists session-level advisory locks as unsupported too [P]. Neither PgBouncer page mentions `set_config(..., true)`, so that it is safe is an inference from "one server connection per transaction" plus PostgreSQL's "only during the current transaction". The inference is sound but unconfirmed. A direct consequence for this app: `init_db` takes `pg_advisory_lock` on a dedicated connection, which a transaction-mode pooler does not support. Run migrations over a direct connection or use `pg_advisory_xact_lock`.

**Files in `bytea`.** PostgreSQL limits any value to 1 GB, out-of-line (TOAST) values are fetched only when the column is selected, and updates that do not touch the column pay no TOAST cost [P]. So queries that do not select `content` are not slowed by file size. `bytea` is sent as hex in the text protocol, two characters per byte, so a 25 MB recording is about 50 MB on the wire in text mode [P for the encoding; the doubling is arithmetic]. The sub-agent found nothing on psycopg 3's binary behaviour for `bytea`, and my earlier assumption that normal traffic is binary is unverified, so assume text until measured. The PostgreSQL wiki lists the trade-off: files in the database get ACID and automatic replication, but cost "a performance hit", more server memory, and backups that "can take significantly longer" [E: wiki.postgresql.org/wiki/BinaryFilesInDB]. No source quantified WAL or backup growth, and a search snippet claiming database reads are "roughly ten times slower" than files was not opened and should not be used.

**Observability.** `pg_stat_statements` needs `shared_preload_libraries` and a restart; `track_planning` is off by default because of its cost [P]. `EXPLAIN ANALYZE` executes the statement, so wrap writes in a rolled-back transaction [P]. `auto_explain` has `log_min_duration` off by default and `log_analyze` "can have an extremely negative impact" [P]. The logging docs use 250 ms only as an example threshold [P]; the repo's 200 ms is its own choice. No authoritative OLTP latency budget was found, so none is given here.

**Encryption.** PostgreSQL's documentation says disk encryption protects only against stolen drives, `pgcrypto` leaves the key and plaintext briefly on the server, and only client-side encryption protects against an untrusted server administrator; it lists SSL for transport [P: postgresql.org/docs/current/encryption-options.html]. For the connection, `sslmode=verify-full` protects against interception and impersonation, `require` does not protect against impersonation, and the default `prefer` is described as making "no sense from a security point of view" [P: libpq-ssl]. This repo takes `DATABASE_URL` unmodified, so whether TLS is verified depends on the deployment string, which I could not see. `pgaudit` logs to the PostgreSQL log, warns of latency impact, and has `log_parameter` off by default; turning it on would write PHI into logs [E]. Whether it records `app.user_id` is not documented in what was read.

### 7.4 Optimisation order

1. Measure first: enable `pg_stat_statements`, set a 200 ms slow-query log (the repo's plan already says this), and record p50/p95 per route for the 100 routes.
2. Fix `file_store.put` to `INSERT … ON CONFLICT DO UPDATE` without loading content.
3. Move the dashboard and timeline reads to indexed SQL, using the views only after the projector exists.
4. Move files to object storage, keeping the SHA-256 in the database.
5. Raise or right-size the pool from measured concurrency, and consider PgBouncer in transaction mode (safe with `set_config(..., true)` because the setting is transaction-local).
6. Only then partition `timeline_events` and the fact tables by tenant, which the plan defers until a second hospital exists.

## 8. Modernisation roadmap

| # | Action | Why | Rough size |
|---|---|---|---|
| 1 | Fail-closed identity, then real sign-in (OIDC or local Argon2id), server session, user from session | Everything else depends on it; today anyone is Admin | large |
| 2 | One fetch-by-id helper that checks patient ownership; apply to drafts, alerts, referrals, tasks, discharge, audit | Closes the IDOR list | medium |
| 3 | Confirm the app connects as a non-superuser, non-owner role; add a CI test that cross-tenant reads return 0 rows (the plan already specifies it) | RLS is only as good as the role | small |
| 4 | Audit rows with user id, request id, IP; revoke `UPDATE`/`DELETE`; hash chain with external anchor | Attribution and tamper evidence | medium |
| 5 | Remove or guard `POST /api/demo/reset` and `/progress-notes/report` | Critical findings in the assessment | small |
| 6 | Allowlist upload content types, `nosniff`, `Content-Disposition` | Stored XSS | small |
| 7 | Repository layer over the six core aggregates | Portability and testability | large |
| 8 | Measure real latency, then fix `file_store.put` and the dashboard | Evidence before optimisation | small–medium |
| 9 | Files to object storage with envelope encryption | Backup size, blast radius, portability | medium |
| 10 | Decide the projector: build it or remove migration `0003` | Remove dead schema | medium |

## 9. Risks and uncertainties

- **Nothing here was run.** No test, query or benchmark was executed. The security assessment says the same of itself.
- **The unused-table finding rests on grep.** Dynamic table names or raw SQL built from strings would escape it. For `notes`, `note_claims` and `findings` I could not separate real use from the English words.
- **Feature-to-table mapping** comes from route-module imports and the test names, not a trace of each handler.
- **Latency figures are the repo's own, on unused structures,** with no hardware stated in the lines read.
- **MongoDB claims** came from search summaries; the sub-agent did not open the pages. The absence of FK/RLS/triggers in MongoDB has no citation.
- **Source conflicts left open:** Relational Migrator snapshot-only versus continuous sync; ASVS 5.0 requirement counts per chapter (V6 is 44 or 47, V16 is 17 or 19); the browser-apps OAuth document's RFC status; CockroachDB versus Yugabyte compatibility claims (vendor against vendor).
- **Compliance dates and thresholds** (DPDP, ABDM, HIPAA) come from secondary summaries; verify against the Gazette and eCFR. This is not legal advice.
- **Not researched:** identity-provider comparison (Keycloak, Authentik, Ory, Auth0, Cognito, Entra), OWASP's Authorization and Session cheat-sheet text, and the primary DPDP Rules text.

## 10. Sources

Repo (read directly): `backend/app/db.py`, `db_migrations.py`, `config.py`, `main.py`, `models.py`, `models_ext/*`, `services/identity.py`, `services/file_store.py`, `services/timeline.py`, `routes/platform.py`, `alembic/sql/0001`–`0008`, `docs/security/Security-Assessment.md`, `docs/postgresql/MediBytes-Clinical-Database-Design.md` (sections 14.2 and the "does not scale" summary), `MediBytes-Clinical-Database-Implementation-Plan.md`, `clinical-db/scale_check.sql`.

External, by topic (tag in brackets):
- MongoDB data modelling: https://mongodb.com/docs/manual/data-modeling/concepts/embedding-vs-references/ [P]; https://mongodb.com/developer/products/mongodb/modernizing-rdbms-schemas-mongodb-document [P, vendor blog]; https://www.mongodb.com/docs/relational-migrator/getting-started/ [P]; https://www.mongodb.com/docs/current/core/transactions-production-consideration/ [P]; https://www.mongodb.com/docs/v6.0/core/schema-validation/specify-json-schema/ [P]; https://www.mongodb.com/docs/manual/core/views/ [P]; https://www.mongodb.com/docs/manual/core/gridfs/ [P].
- Files and storage: https://www.postgresql.org/docs/current/storage-toast.html [P]; https://www2.medplum.com/docs/fhir-datastore/binary-data [P]; https://www.enterprisedb.com/postgres-tutorials/postgresql-toast-and-working-blobsclobs-explained [E].
- Healthcare stores: https://medplum.com/docs/contributing/search-architecture [P]; https://www.health-samurai.io/docs/aidbox/database/overview [P]; https://hapifhir.io/hapi-fhir/docs/server_jpa/schema.html [P, not read]; https://chat-archive.fhir.org/stream/179167-hapi/topic/hapi.20jpa.20server.20with.20mongodb.html [L].
- Outbox and CDC: https://debezium.io/documentation/reference/2.4/transformations/outbox-event-router.html [P]; https://developers.redhat.com/articles/2021/07/30/avoiding-dual-writes-event-driven-applications [E].
- Alternatives: https://docs.cloud.google.com/alloydb/docs/overview [P]; https://www.cockroachlabs.com/compare-cockroachdb-vs-postgresql-dev [L]; https://yugabyte.com/postgresql/compare-postgresql-compatibility [L]; https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-relational-modeling.html [P].
- Authentication and sessions: https://cheatsheetseries.owasp.org/IndexASVS.html [P]; https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html [P]; https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/ [P]; https://datatracker.ietf.org/doc/draft-ietf-oauth-browser-based-apps/ [P]; https://www.postgresql.org/docs/current/functions-admin.html [P]; https://github.com/pgaudit/pgaudit [P]; https://www.pgedge.com/blog/it-depends-using-session-variables-in-postgres [E]; https://dev.to/wenceslaudev/postgres-rls-multi-tenancy-two-traps-that-silently-disable-your-policies-5gn8 [L].
- PostgreSQL performance and security: https://www.postgresql.org/docs/current/ddl-rowsecurity.html [P]; https://www.postgresql.org/docs/current/sql-createview.html [P]; https://supabase.com/docs/guides/database/postgres/row-level-security [E]; https://www.pgbouncer.org/features.html [P]; https://www.pgbouncer.org/config.html [P]; https://docs.sqlalchemy.org/en/20/core/pooling.html [P]; https://wiki.postgresql.org/wiki/Number_Of_Database_Connections [P]; https://github.com/brettwooldridge/HikariCP/wiki/About-Pool-Sizing [E]; https://www.postgresql.org/docs/current/datatype-binary.html [P]; https://wiki.postgresql.org/wiki/BinaryFilesInDB [E]; https://www.postgresql.org/docs/current/pgstatstatements.html [P]; https://www.postgresql.org/docs/current/sql-explain.html [P]; https://www.postgresql.org/docs/current/auto-explain.html [P]; https://www.postgresql.org/docs/current/runtime-config-logging.html [P]; https://www.postgresql.org/docs/current/encryption-options.html [P]; https://www.postgresql.org/docs/current/libpq-ssl.html [P]; https://github.com/pgaudit/pgaudit/blob/main/README.md [E].
- Audit integrity: https://aws.amazon.com/s3/features/object-lock [P]; https://docspring.github.io/rack-gateway/deployment/terraform/s3-worm-storage [L].
- Compliance: https://yourstory.com/2025/11/digital-personal-data-protection-rules-2025-rollout-over-18-months [E]; https://www.scconline.com/blog/post/2025/12/26/digital-personal-data-protection-rules-2025-key-highlights/ [E]; https://ourtake.bakerbotts.com/post/102lund/india-notifies-final-rules-for-digital-data-protection-act [E]; https://www.taxmann.com/post/blog/spdi-rules-vs-dpdp-act [E]; https://prsindia.org/files/bills_acts/bills_parliament/2011/IT_Rules_2011.pdf [P]; https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf [P, unread]; https://abdm.gov.in:8081/uploads/health_management_policy_bac9429a79.pdf [P, unread]; https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-C/part-164/subpart-C/section-164.312 [P]; https://www.fiercehealthcare.com/health-tech/feds-push-back-hipaa-security-rule-overhaul-july-2027 [E]; https://www.hhs.gov/hipaa/for-professionals/regulatory-initiatives [P].
