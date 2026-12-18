# MediBytes OPD Pipeline — Consolidated PostgreSQL Design (Revised)

**Document type:** design only. Nothing in this document has been implemented, and none of the tests listed in it have been run unless the verification table below says so.
**Code base inspected:** `simple-demo-main-clean`, branch `feat/leakage-ux` (working tree clean).
**Revision:** this document is `MediBytes-OPD-PostgreSQL-Design-FINAL.md` with the seven corrections of the "independent review of the final document" applied (see the Appendix, part B). The FINAL document itself is unchanged.
**Sources consolidated:**
1. "MediBytes OPD pipeline: consolidated PostgreSQL design (design only)" — previous consolidated design.
2. "Final focused review: six remaining design issues" — six corrections (Appendix, part A).
3. Independent review of `MediBytes-OPD-PostgreSQL-Design-FINAL.md` — seven findings (Appendix, part B).

---

## Status at a glance

| Question | Answer |
|---|---|
| **Design approval** | **Ready for team-lead review.** 16 decisions (D1–D16) are open; each has a PROVISIONAL choice that preserves current behaviour. |
| **Implementation readiness** | **Not ready for implementation.** Blockers B1–B5 (section 18) must be cleared first. Production additionally requires B4. |
| **What may start after design approval** | Only the SQLite-only preparatory phase (Alembic baseline that changes nothing + the B1 code prerequisites), run against **fresh or copied** SQLite databases — see section 14, "SQLite preparatory phase". The preserved manual-test SQLite file is never opened by that work and never modified; all migration work reads a *copy*. |

**Verification status of the SQL and code in this document**

| Part | Status |
|---|---|
| File-path regular expressions (section 8) | **Executed** on a throw-away PostgreSQL 18.7 instance (`standard_conforming_strings = on`): 53 cases, all behaved as designed. |
| Windows → forward-slash path conversion (section 8) | **Executed** in memory on Python 3.11.9 / win32 (no files, no database): `rel.as_posix()` and `PurePosixPath(rel).as_posix()` both give `notes/evt_….html`; converting through `str(rel)` gives `notes\evt_….html`. |
| Everything else (tables, CHECKs including the corrected `ck_tj_six_sections`, foreign keys, triggers including the production deletion trigger, `IS JSON`, deferred constraints, `ON UPDATE CASCADE`, privileges) | **Not executed.** Written against documented PostgreSQL behaviour; must be proven on a PostgreSQL 18 test database (blocker B2). |
| Data counts quoted in sections 7, 12, 13 and 16 (patients, jobs, intakes, consent events, notes…) | **Read-only queries on a copy** of the manual-test SQLite database during earlier analysis. Not run on PostgreSQL. The patient preflight (section 12) has **not** been run yet. |
| All test suites listed in sections 6, 7, 8, 10, 11, 14 and 16 | **Designed, not run.** |

**Labels:** **PROVISIONAL** = keeps today's behaviour until the team lead decides · **[D#]** = team-lead decision (section 17) · **[B#]** = implementation blocker (section 18).

---

## 1. Final table list

| # | Table | Status | Purpose |
|---|---|---|---|
| 1 | `deployment_info` | NEW (infrastructure) | One row: is this database `demo` or `production`. The database deletion triggers (sections 6.3, 6.4, 6.6) and the application startup check (section 10) read it. |
| 2 | `users` | NEW | The 5 identities defined in code, so records can reference a user instead of a free-text name. |
| 3 | `patients` | CHANGE | Registered patients. |
| 4 | `encounters` | CHANGE | Visits (OPD / IPD / ICU). |
| 5 | `documents` | CHANGE | Stored files (signed notes, lab images): relative paths + hashes. |
| 6 | `llm_calls` | EXISTING (types only) | Log of note-generation calls; referenced by drafts. |
| 7 | `timeline_events` | CHANGE | **The clinical record and source of truth.** Payload meaning preserved exactly. |
| 8 | `drafts` | CHANGE | Editable notes before signing. |
| 9 | `intake_captures` | NEW | Replaces the 27 `uploads/intake/*/meta.json` files. |
| 10 | `transcription_jobs` | CHANGE | MediBytes API jobs; placeholder ids become NULL; six-section validation. |
| 11 | `consultation_notes` | NEW | One row per signed OPD note; enforces one current note per visit. |
| 12 | `audit_entries` | CHANGE | Audit history; append-only in production. |

**Also migrated with type mapping only (no new constraints in phase 1) — 13 existing tables used by F2–F13:**
`tasks`, `alerts`, `document_requests`, `investigation_requests`, `referrals`, `bill_line_items`, `claim_reviews`, `credit_account`, `credit_ledger`, `tariff_items`, `f06_reconciliation_decisions`, `integration_syncs`, `outbound_messages`.

**Final table count**

| Group | Tables | Count |
|---|---|---|
| Phase-1 OPD tables — new | `deployment_info`, `users`, `intake_captures`, `consultation_notes` | 4 |
| Phase-1 OPD tables — changed | `patients`, `encounters`, `documents`, `timeline_events`, `drafts`, `transcription_jobs`, `audit_entries` | 7 |
| Phase-1 OPD tables — type mapping only | `llm_calls` | 1 |
| Other existing tables — type mapping only | the 13 listed above | 13 |
| **Total** | | **25** |

12 phase-1 tables = 4 new + 7 changed + 1 type-mapping only. The **21 existing tables** (7 changed + 1 + 13) are exactly the 21 `__tablename__` declarations in the current models (16 in `backend/app/models.py`, 5 in `backend/app/models_ext/`).

**Deliberately excluded from phase 1**

| Item | Reason |
|---|---|
| `note_items`, `note_item_sources` | Optional evidence tables; nothing needs them yet; rebuildable from the payload later **[D14]**. |
| `transcript_sections` / generated section columns | One CHECK enforces the six sections (section 7); no demonstrated query need. |
| `consents` table | The consent timeline event is authoritative after registration (section 9). |
| `encounter_care_team` **[D1]**, review / co-sign columns **[D2, D5]** | Depend on decisions or later phases. (`user_sessions` was added with the login phase: migration 0009.) |
| Diagnosis / prescription tables | The OPD pipeline does not produce structured diagnoses or prescriptions. |

---

## 2. Conventions

| Item | Rule |
|---|---|
| IDs | Existing text ids kept unchanged as `varchar(64)` (`pat_…`, `enc_…`, `evt_…`, `itk_…`, `u_…`, audio ids). No UUID conversion — URLs, files (`notes/evt_*.html`) and the frontend depend on them. |
| Free text | Existing unbounded `String` columns → `text`. No new length limits unless the API already enforces one. |
| Timestamps | **PROVISIONAL [D8]:** `timestamp(6) without time zone`, holding IST wall-clock values exactly as today. Database defaults use `(now() AT TIME ZONE 'Asia/Kolkata')` so they never depend on the server's timezone. If D8 approves UTC storage, these columns become `timestamp(6) with time zone` and existing values are converted *as IST*. |
| Existing JSON columns | **PROVISIONAL [D9]:** `json` (what SQLAlchemy `JSON` produces on PostgreSQL; preserves the exact stored text and key order). New tables use `jsonb`. |
| Foreign keys | `ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED`: deletion of referenced rows is still blocked, but checked at commit, so the existing demo reset/purge (which delete many tables in one transaction in an order immediate checks would reject) keep working. Production deletions are blocked separately, at database level, by the production login's privileges (section 11) and the production deletion trigger (section 6.6). |
| Composite foreign keys | PostgreSQL's default `MATCH SIMPLE` skips the whole check when any column is NULL. Every place where that matters has an explicit CHECK (section 4). |
| PostgreSQL version | **PROVISIONAL [D16]:** 18 (PostgreSQL 18.7 is installed locally). `IS JSON` needs 16+. |
| Roles | Exactly the role ids in `backend/app/services/identity.py`: `doctor` (labelled Admin), `senior_doctor`, `junior_doctor`, `nurse`, and `integration` (`SYSTEM_ROLE`). The value `'system'` exists only in `actor_type` / `author_type` columns, never as a role. |

---

## 3. Table definitions

Tables are created with primary keys, UNIQUE, NOT NULL and defaults. CHECK constraints are shown inline for readability; during migration they are added after loading (section 12).

```sql
-- 1 deployment_info ───────────────────────────────────────────────
CREATE TABLE deployment_info (
  singleton   boolean     PRIMARY KEY DEFAULT true CHECK (singleton),
  environment varchar(12) NOT NULL CHECK (environment IN ('demo','production'))
);

-- 2 users ─────────────────────────────────────────────────────────
CREATE TABLE users (
  id            varchar(64) PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9_]*$'),
  display_name  text        NOT NULL CHECK (btrim(display_name) <> ''),
  role          varchar(32) NOT NULL CHECK (role IN ('doctor','senior_doctor','junior_doctor','nurse','integration')),
  is_person     boolean     NOT NULL DEFAULT true,
  email         varchar(254) NULL,
  password_hash text        NULL,
  is_active     boolean     NOT NULL DEFAULT true,
  created_at    timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  updated_at    timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT ck_users_machine          CHECK ((role = 'integration') = (NOT is_person)),
  CONSTRAINT ck_users_machine_no_login CHECK (is_person OR password_hash IS NULL)
);
CREATE UNIQUE INDEX uq_users_email ON users (lower(email)) WHERE email IS NOT NULL;

-- 3 patients ──────────────────────────────────────────────────────
CREATE TABLE patients (
  id                 varchar(64) PRIMARY KEY,
  mrn                varchar(32) NOT NULL,
  name               text        NOT NULL CHECK (btrim(name) <> ''),   -- API must trim and return 422 first (B1, section 14)
  age                integer     NOT NULL CHECK (age BETWEEN 0 AND 130),   -- same range as PatientCreate
  sex                text        NOT NULL CHECK (btrim(sex) <> ''),    -- API must trim and return 422 first (B1, section 14)
  allergies          json        NOT NULL DEFAULT '[]'::json CHECK (json_typeof(allergies) = 'array'),
  problems           json        NOT NULL DEFAULT '[]'::json CHECK (json_typeof(problems) = 'array'),
  weight_kg          double precision NULL CHECK (weight_kg > 0),
  height_cm          double precision NULL CHECK (height_cm > 0),
  code_status        text        NOT NULL DEFAULT 'Full code',
  created_by_user_id varchar(64) NULL,
  created_at         timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT uq_patients_mrn UNIQUE (mrn)   -- _next_mrn() is NOT concurrency-safe: retry required (B1, section 14)
);
CREATE INDEX ix_patients_name_age ON patients (lower(name), age);   -- register_patient() duplicate check

-- 4 encounters ────────────────────────────────────────────────────
CREATE TABLE encounters (
  id                varchar(64) PRIMARY KEY,
  patient_id        varchar(64) NOT NULL,
  kind              varchar(8)  NOT NULL DEFAULT 'IPD' CHECK (kind IN ('OPD','IPD','ICU')),
  ward              text NULL,
  bed               text NULL,
  attending         text NULL,                 -- name as stored today (display)
  attending_user_id varchar(64) NULL,
  admitted_at       timestamp(6) without time zone NULL,
  discharged_at     timestamp(6) without time zone NULL,
  status            varchar(12) NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed','discharged')),
  created_at        timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT ck_enc_dates CHECK (discharged_at IS NULL OR admitted_at IS NULL OR discharged_at >= admitted_at),
  CONSTRAINT uq_enc_id_patient UNIQUE (id, patient_id)
);
CREATE INDEX ix_enc_patient_status   ON encounters (patient_id, status);
CREATE INDEX ix_enc_patient_admitted ON encounters (patient_id, admitted_at DESC);

-- 5 documents ─────────────────────────────────────────────────────
CREATE TABLE documents (
  id              varchar(64) PRIMARY KEY,
  patient_id      varchar(64) NOT NULL,
  encounter_id    varchar(64) NULL,
  filename        text NULL,
  mime            text NULL,
  path            text NULL,                   -- column name kept; content becomes relative
  file_size_bytes bigint NULL CHECK (file_size_bytes >= 0),
  file_sha256     char(64) NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  image_kind      text NOT NULL DEFAULT 'file',
  doc_type        text NOT NULL DEFAULT 'lab_report',
  ocr_status      varchar(24) NOT NULL DEFAULT 'pending'
                  CHECK (ocr_status IN ('pending','needs_confirmation','needs_manual_entry','reviewed','confirmed')),
  raw_text        text NULL,
  extracted       json NOT NULL DEFAULT '{}'::json,
  uploaded_by     text NULL,
  uploaded_at     timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  confirmed_by    text NULL,
  confirmed_at    timestamp(6) without time zone NULL,
  CONSTRAINT ck_documents_path CHECK (path IS NULL OR path = '' OR (
        length(path) <= 255
    AND path ~ '^[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+)+$'
    AND path !~ '(^|/)\.+(/|$)'
    AND path !~ '\.(/|$)')),
  CONSTRAINT uq_doc_id_patient UNIQUE (id, patient_id)
);
CREATE INDEX ix_docs_patient ON documents (patient_id, doc_type, uploaded_at DESC);

-- 6 llm_calls (existing; types only) ──────────────────────────────
CREATE TABLE llm_calls (
  id varchar(64) PRIMARY KEY, feature text NOT NULL, prompt_version text NULL, prompt_hash text NULL,
  model text NULL, temperature double precision NULL, context_hash text NULL,
  request_json json NULL, response_json json NULL, status text NULL, validation_errors json NULL,
  latency_ms integer NULL, input_tokens integer NULL, output_tokens integer NULL, mode text NULL,
  created_at timestamp(6) without time zone NULL
);

-- 7 timeline_events ───────────────────────────────────────────────
CREATE TABLE timeline_events (
  id                  varchar(64) PRIMARY KEY,
  patient_id          varchar(64) NOT NULL,
  encounter_id        varchar(64) NULL,
  type                text NOT NULL,
  subtype             text NULL,               -- mixed case today ('F1' / 'f1'): kept as-is
  title               text NOT NULL,
  body_text           text NULL,
  payload             json NOT NULL DEFAULT '{}'::json CHECK (json_typeof(payload) = 'object'),
  source              text NOT NULL DEFAULT 'seed',
  author_type         text NOT NULL DEFAULT 'system',
  author_name         text NOT NULL DEFAULT 'System',
  status              varchar(20) NOT NULL DEFAULT 'approved' CHECK (status IN ('approved','superseded')),
  confidence          double precision NULL CHECK (confidence >= 0 AND confidence <= 1),
  supersedes_event_id varchar(64) NULL,        -- the ONLY place the "replaces" link is stored
  occurred_at         timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  created_at          timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  approved_by         text NULL,
  approved_by_user_id varchar(64) NULL,
  approved_at         timestamp(6) without time zone NULL,
  document_id         varchar(64) NULL,
  CONSTRAINT ck_evt_opd_needs_visit CHECK (type NOT IN ('consult_note','transcript','consent') OR encounter_id IS NOT NULL),
  CONSTRAINT uq_evt_supersedes  UNIQUE (supersedes_event_id),
  CONSTRAINT uq_evt_id_pat      UNIQUE (id, patient_id),
  CONSTRAINT uq_evt_id_pat_enc  UNIQUE (id, patient_id, encounter_id),
  CONSTRAINT uq_evt_typed       UNIQUE (id, patient_id, encounter_id, type),          -- consent link target
  CONSTRAINT uq_evt_note_target UNIQUE (id, patient_id, encounter_id, type, status)   -- consultation_notes target
);
CREATE INDEX ix_evt_patient_time ON timeline_events (patient_id, occurred_at DESC);
CREATE INDEX ix_evt_enc_type     ON timeline_events (encounter_id, type, status);
CREATE INDEX ix_evt_type_subtype ON timeline_events (type, subtype);

-- 8 drafts ────────────────────────────────────────────────────────
CREATE TABLE drafts (
  id                     varchar(64) PRIMARY KEY,
  feature                varchar(16) NOT NULL,
  patient_id             varchar(64) NOT NULL,
  encounter_id           varchar(64) NOT NULL,     -- always set by create_draft() and revisions; 0 NULLs in data
  status                 varchar(20) NOT NULL DEFAULT 'draft_ready'
                         CHECK (status IN ('draft_ready','human_edited','approved','rejected')),
  content                json NOT NULL DEFAULT '{}'::json CHECK (json_typeof(content) = 'object'),
  schema_version         text NOT NULL DEFAULT 'v1',
  prompt_version         text NOT NULL DEFAULT 'v1',
  model                  text NULL,
  llm_call_id            varchar(64) NULL,
  evidence_event_ids     json NOT NULL DEFAULT '[]'::json,
  created_from_event_ids json NOT NULL DEFAULT '[]'::json,
  edited_by              text NULL,
  edited_by_user_id      varchar(64) NULL,
  approved_by            text NULL,
  approved_by_user_id    varchar(64) NULL,
  rejected_reason        text NULL,
  committed_event_id     varchar(64) NULL,
  idempotency_key        text NULL,
  created_by_user_id     varchar(64) NULL,
  created_at             timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  updated_at             timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT ck_drafts_rejected   CHECK (status <> 'rejected' OR rejected_reason IS NOT NULL),
  CONSTRAINT ck_drafts_approved   CHECK (status <> 'approved' OR committed_event_id IS NOT NULL),
  CONSTRAINT uq_drafts_committed  UNIQUE (committed_event_id),
  CONSTRAINT uq_drafts_id_pat_enc UNIQUE (id, patient_id, encounter_id)
);
CREATE UNIQUE INDEX uq_drafts_idem ON drafts (idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX ix_drafts_lookup ON drafts (patient_id, encounter_id, feature, status);

-- 9 intake_captures ───────────────────────────────────────────────
CREATE TABLE intake_captures (
  id                    varchar(64) PRIMARY KEY CHECK (id ~ '^itk_[0-9a-f]{12}$'),
  kind                  varchar(10) NOT NULL CHECK (kind IN ('audio','document')),
  status                varchar(10) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','ready','failed')),
  original_filename     text NOT NULL,
  mime_type             text NOT NULL,
  storage_path          text NOT NULL,
  file_size_bytes       bigint NULL CHECK (file_size_bytes >= 0),
  file_sha256           char(64) NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  file_verified_at      timestamp(6) without time zone NULL,
  doc_type              varchar(30) NULL CHECK (doc_type IN ('prescription','discharge_summary')),
  consent_given         boolean NOT NULL DEFAULT false,
  consent_by_user_id    varchar(64) NULL,
  consent_by_name       text NULL,
  consent_at            timestamp(6) without time zone NULL,
  consent_event_id      varchar(64) NULL,
  consent_event_type    text NULL,              -- always 'consent' when consent_event_id is set
  error                 text NULL,
  extraction_method     text NULL,
  text_found            boolean NULL,
  extracted_fields      jsonb NULL CHECK (extracted_fields IS NULL OR jsonb_typeof(extracted_fields) = 'object'),
  extracted_values      jsonb NULL,
  preview               jsonb NULL,
  extracted_purged_at   timestamp(6) without time zone NULL,
  attached_patient_id   varchar(64) NULL,
  attached_encounter_id varchar(64) NULL,
  attached_at           timestamp(6) without time zone NULL,
  created_by_user_id    varchar(64) NULL,
  created_at            timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  updated_at            timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT ck_intake_path CHECK (
        storage_path ~ '^intake/itk_[0-9a-f]{12}/[A-Za-z0-9_.-]{1,80}$'
    AND storage_path !~ '/\.+$'
    AND storage_path !~ '\.$'),
  CONSTRAINT ck_intake_audio_consent     CHECK (kind <> 'audio' OR (consent_given AND consent_at IS NOT NULL AND consent_by_name IS NOT NULL)),
  CONSTRAINT ck_intake_attach_pair       CHECK ((attached_patient_id IS NULL) = (attached_encounter_id IS NULL)),
  CONSTRAINT ck_intake_attach_time       CHECK ((attached_patient_id IS NULL) = (attached_at IS NULL)),
  CONSTRAINT ck_intake_consent_event     CHECK (consent_event_id IS NULL OR attached_patient_id IS NOT NULL),
  CONSTRAINT ck_intake_consent_type      CHECK (consent_event_type IS NULL OR consent_event_type = 'consent'),
  CONSTRAINT ck_intake_consent_type_pair CHECK ((consent_event_id IS NULL) = (consent_event_type IS NULL)),
  CONSTRAINT ck_intake_document_no_consent CHECK (kind = 'audio' OR consent_event_id IS NULL),
  -- "attached audio intake MUST have a consent link" is deliberately NOT a CHECK: an ORM flush can write the
  -- attachment before the link. It is enforced at commit by check_intake_invariants() (section 6.1).
  CONSTRAINT ck_intake_failed_error      CHECK (status <> 'failed' OR error IS NOT NULL),
  CONSTRAINT uq_intake_consent_event     UNIQUE (consent_event_id),
  CONSTRAINT uq_intake_id_patient        UNIQUE (id, attached_patient_id)
);
CREATE INDEX ix_intake_status   ON intake_captures (status);
CREATE INDEX ix_intake_attached ON intake_captures (attached_patient_id) WHERE attached_patient_id IS NOT NULL;

-- 10 transcription_jobs ───────────────────────────────────────────
CREATE TABLE transcription_jobs (
  audio_id                  varchar(64) PRIMARY KEY,
  patient_id                varchar(64) NULL,   -- NULL while the job belongs to an unattached intake (was 'intake:<id>')
  encounter_id              varchar(64) NULL,   -- NULL while the job belongs to an unattached intake (was '')
  intake_id                 varchar(64) NULL,
  feature                   varchar(16) NOT NULL DEFAULT 'F1',
  role                      varchar(32) NULL,
  company_id                integer NOT NULL DEFAULT 1,
  upload_filename           text NOT NULL,
  content_type              text NOT NULL,
  submitted_by              text NOT NULL,
  submitted_by_user_id      varchar(64) NULL,
  job_id                    text NULL,
  job_status                varchar(10) NOT NULL DEFAULT 'queued' CHECK (job_status IN ('queued','running','succeeded','failed')),
  job_error                 text NULL,
  delivery_state            varchar(20) NOT NULL DEFAULT 'pending',
  delivery_attempts         integer NOT NULL DEFAULT 0 CHECK (delivery_attempts >= 0),
  delivery_last_http_status integer NULL,
  delivery_last_error       text NULL,
  delivery_hims_reply       text NULL,
  delivery_delivered_at     timestamp(6) without time zone NULL,
  delivery_next_attempt_at  timestamp(6) without time zone NULL,
  transcript_event_id       varchar(64) NULL,
  draft_id                  varchar(64) NULL,
  note_content              text NULL,           -- stays text: code writes json.dumps(...)
  needs_review              text NULL,
  raw_response              text NULL,           -- NOT JSON in existing data: no JSON check
  credit_charged            boolean NOT NULL DEFAULT false,
  created_at                timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  updated_at                timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  callback_received_at      timestamp(6) without time zone NULL,
  last_status_checked_at    timestamp(6) without time zone NULL,
  CONSTRAINT ck_tj_owner             CHECK (patient_id IS NOT NULL OR intake_id IS NOT NULL),
  CONSTRAINT ck_tj_enc_pair          CHECK (encounter_id IS NULL OR patient_id IS NOT NULL),
  CONSTRAINT ck_tj_event_needs_visit CHECK (transcript_event_id IS NULL OR (patient_id IS NOT NULL AND encounter_id IS NOT NULL)),
  CONSTRAINT ck_tj_draft_needs_visit CHECK (draft_id IS NULL OR (patient_id IS NOT NULL AND encounter_id IS NOT NULL)),
  CONSTRAINT ck_tj_note_json         CHECK (note_content IS JSON OBJECT),
  CONSTRAINT ck_tj_review_json       CHECK (needs_review IS JSON ARRAY),
  -- A missing key makes its comparison NULL, and a CHECK that evaluates to NULL passes.
  -- COALESCE(..., false) turns "unknown" into "rejected" (section 7).
  CONSTRAINT ck_tj_six_sections CHECK (
      note_content IS NULL OR COALESCE(
            jsonb_typeof((note_content::jsonb) -> 'present_illness')      = 'string'
        AND jsonb_typeof((note_content::jsonb) -> 'examination_findings') = 'string'
        AND jsonb_typeof((note_content::jsonb) -> 'previous_diagnosis')   = 'string'
        AND jsonb_typeof((note_content::jsonb) -> 'plan_of_management')   = 'string'
        AND jsonb_typeof((note_content::jsonb) -> 'diet_instructions')    = 'string'
        AND jsonb_typeof((note_content::jsonb) -> 'general_instructions') = 'string',
        false
      )
  ),
  CONSTRAINT ck_tj_succeeded_note    CHECK (job_status <> 'succeeded' OR note_content IS NOT NULL),
  CONSTRAINT uq_tj_intake UNIQUE (intake_id),
  CONSTRAINT uq_tj_event  UNIQUE (transcript_event_id),
  CONSTRAINT uq_tj_draft  UNIQUE (draft_id)
);
CREATE INDEX ix_tj_patient_enc ON transcription_jobs (patient_id, encounter_id, created_at DESC);   -- list_jobs()
CREATE INDEX ix_tj_status      ON transcription_jobs (job_status);
CREATE INDEX ix_tj_feature     ON transcription_jobs (feature);

-- 11 consultation_notes ───────────────────────────────────────────
CREATE TABLE consultation_notes (
  event_id          varchar(64) PRIMARY KEY,     -- the existing consult_note event id (no new id format)
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64) NOT NULL,
  event_type        text        NOT NULL DEFAULT 'consult_note' CHECK (event_type = 'consult_note'),
  event_status      varchar(20) NOT NULL,        -- kept equal to the event's status by FK ON UPDATE CASCADE
  draft_id          varchar(64) NULL,
  document_id       varchar(64) NULL,
  format            varchar(10) NOT NULL CHECK (format IN ('opd_v1','opd_v2','legacy')),
  signed_by_name    text NOT NULL,
  signed_by_user_id varchar(64) NULL,
  signed_at         timestamp(6) without time zone NOT NULL,
  html_sha256       char(64) NULL CHECK (html_sha256 ~ '^[0-9a-f]{64}$'),
  created_at        timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata'),
  CONSTRAINT ck_notes_non_legacy CHECK (format = 'legacy' OR (draft_id IS NOT NULL AND document_id IS NOT NULL)),
  CONSTRAINT uq_notes_draft      UNIQUE (draft_id),
  CONSTRAINT uq_notes_document   UNIQUE (document_id)
);
CREATE UNIQUE INDEX uq_one_current_note ON consultation_notes (encounter_id) WHERE event_status = 'approved';
CREATE INDEX ix_notes_patient ON consultation_notes (patient_id, signed_at DESC);
-- No supersedes column here: the "replaces" chain is read from timeline_events.supersedes_event_id
-- via event_id, so the two can never disagree.

-- 12 audit_entries ────────────────────────────────────────────────
CREATE TABLE audit_entries (
  id            varchar(64) PRIMARY KEY,
  actor_type    text NOT NULL DEFAULT 'user',
  actor_name    text NULL,
  actor_user_id varchar(64) NULL,
  action        text NOT NULL,
  entity_type   text NULL,
  entity_id     text NULL,
  patient_id    varchar(64) NULL,               -- deliberately no FK: audit writes are never blocked
  before        json NOT NULL DEFAULT '{}'::json,
  after         json NOT NULL DEFAULT '{}'::json,
  meta          json NOT NULL DEFAULT '{}'::json,
  created_at    timestamp(6) without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata')
);
CREATE INDEX ix_audit_patient ON audit_entries (patient_id, created_at DESC);
CREATE INDEX ix_audit_entity  ON audit_entries (entity_type, entity_id);
```

**Index overhead note:** `timeline_events` carries five extra UNIQUE indexes that exist only as foreign-key targets (same-patient, same-visit, typed consent link, note link, supersedes). This is the cost of enforcing the links in the database rather than only in code.

---

## 4. Foreign keys and NULL protection

Every statement below ends with `ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED NOT VALID;` (written as `…`), except `fk_note_event`, shown in full.

```sql
-- patients / encounters
ALTER TABLE patients   ADD CONSTRAINT fk_pat_created_by FOREIGN KEY (created_by_user_id) REFERENCES users(id) …;
ALTER TABLE encounters ADD CONSTRAINT fk_enc_patient    FOREIGN KEY (patient_id)        REFERENCES patients(id) …;
ALTER TABLE encounters ADD CONSTRAINT fk_enc_attending  FOREIGN KEY (attending_user_id) REFERENCES users(id) …;
-- documents
ALTER TABLE documents ADD CONSTRAINT fk_doc_patient FOREIGN KEY (patient_id)               REFERENCES patients(id) …;
ALTER TABLE documents ADD CONSTRAINT fk_doc_visit   FOREIGN KEY (encounter_id, patient_id) REFERENCES encounters(id, patient_id) …;
-- timeline_events
ALTER TABLE timeline_events ADD CONSTRAINT fk_evt_patient    FOREIGN KEY (patient_id)                      REFERENCES patients(id) …;
ALTER TABLE timeline_events ADD CONSTRAINT fk_evt_visit      FOREIGN KEY (encounter_id, patient_id)        REFERENCES encounters(id, patient_id) …;
ALTER TABLE timeline_events ADD CONSTRAINT fk_evt_document   FOREIGN KEY (document_id, patient_id)         REFERENCES documents(id, patient_id) …;
ALTER TABLE timeline_events ADD CONSTRAINT fk_evt_supersedes FOREIGN KEY (supersedes_event_id, patient_id) REFERENCES timeline_events(id, patient_id) …;
ALTER TABLE timeline_events ADD CONSTRAINT fk_evt_approver   FOREIGN KEY (approved_by_user_id)             REFERENCES users(id) …;
-- drafts
ALTER TABLE drafts ADD CONSTRAINT fk_draft_patient   FOREIGN KEY (patient_id)               REFERENCES patients(id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_visit     FOREIGN KEY (encounter_id, patient_id) REFERENCES encounters(id, patient_id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_llm       FOREIGN KEY (llm_call_id)              REFERENCES llm_calls(id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_committed FOREIGN KEY (committed_event_id, patient_id, encounter_id)
                                                      REFERENCES timeline_events(id, patient_id, encounter_id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_editor    FOREIGN KEY (edited_by_user_id)   REFERENCES users(id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_approver  FOREIGN KEY (approved_by_user_id) REFERENCES users(id) …;
ALTER TABLE drafts ADD CONSTRAINT fk_draft_creator   FOREIGN KEY (created_by_user_id)  REFERENCES users(id) …;
-- intake_captures
ALTER TABLE intake_captures ADD CONSTRAINT fk_intake_patient FOREIGN KEY (attached_patient_id) REFERENCES patients(id) …;
ALTER TABLE intake_captures ADD CONSTRAINT fk_intake_visit   FOREIGN KEY (attached_encounter_id, attached_patient_id)
                                                              REFERENCES encounters(id, patient_id) …;
ALTER TABLE intake_captures ADD CONSTRAINT fk_intake_consent
  FOREIGN KEY (consent_event_id, attached_patient_id, attached_encounter_id, consent_event_type)
  REFERENCES timeline_events (id, patient_id, encounter_id, type) …;          -- must be a 'consent' event of the same visit
ALTER TABLE intake_captures ADD CONSTRAINT fk_intake_consent_user FOREIGN KEY (consent_by_user_id) REFERENCES users(id) …;
ALTER TABLE intake_captures ADD CONSTRAINT fk_intake_creator      FOREIGN KEY (created_by_user_id) REFERENCES users(id) …;
-- transcription_jobs
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_patient        FOREIGN KEY (patient_id)               REFERENCES patients(id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_visit          FOREIGN KEY (encounter_id, patient_id) REFERENCES encounters(id, patient_id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_intake_exists  FOREIGN KEY (intake_id)                REFERENCES intake_captures(id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_intake_patient FOREIGN KEY (intake_id, patient_id)    REFERENCES intake_captures(id, attached_patient_id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_event          FOREIGN KEY (transcript_event_id, patient_id, encounter_id)
                                                                    REFERENCES timeline_events(id, patient_id, encounter_id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_draft          FOREIGN KEY (draft_id, patient_id, encounter_id)
                                                                    REFERENCES drafts(id, patient_id, encounter_id) …;
ALTER TABLE transcription_jobs ADD CONSTRAINT fk_tj_submitter      FOREIGN KEY (submitted_by_user_id) REFERENCES users(id) …;
-- consultation_notes
ALTER TABLE consultation_notes ADD CONSTRAINT fk_note_event
  FOREIGN KEY (event_id, patient_id, encounter_id, event_type, event_status)
  REFERENCES timeline_events (id, patient_id, encounter_id, type, status)
  ON UPDATE CASCADE ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED NOT VALID;
ALTER TABLE consultation_notes ADD CONSTRAINT fk_note_draft    FOREIGN KEY (draft_id, patient_id, encounter_id) REFERENCES drafts(id, patient_id, encounter_id) …;
ALTER TABLE consultation_notes ADD CONSTRAINT fk_note_document FOREIGN KEY (document_id, patient_id)          REFERENCES documents(id, patient_id) …;
ALTER TABLE consultation_notes ADD CONSTRAINT fk_note_signer   FOREIGN KEY (signed_by_user_id)                REFERENCES users(id) …;
-- audit
ALTER TABLE audit_entries ADD CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users(id) …;
```

**How `consultation_notes` stays consistent with the timeline**
- `event_type` is fixed to `'consult_note'` and is part of the FK → a note can only reference a consult-note event.
- `event_status` is part of the FK with `ON UPDATE CASCADE` → when `approve_draft()` marks the old event `superseded`, the note row follows in the same statement. Referential actions run immediately even though the check is deferrable.
- `uq_one_current_note` therefore always agrees with the timeline.

**NULL loopholes (MATCH SIMPLE skips the whole composite check if any column is NULL) — and how each is closed**

| Composite FK | NULL that could bypass it | Protection |
|---|---|---|
| `drafts` → committed event (3 columns) | `encounter_id` | `drafts.encounter_id` is **NOT NULL** |
| `transcription_jobs` → event / draft (3 columns) | patient or visit | `ck_tj_event_needs_visit`, `ck_tj_draft_needs_visit` |
| `transcription_jobs` → visit (2 columns) | patient | `ck_tj_enc_pair` |
| `transcription_jobs` → intake + patient | patient (intended while unattached) | `fk_tj_intake_exists` still checks existence; the intake-invariant trigger (section 6.1) enforces the link once attached |
| `intake_captures` → visit | patient | `ck_intake_attach_pair` (both or neither) |
| `intake_captures` → consent event (4 columns) | patient, visit or type | `ck_intake_consent_event` + `ck_intake_attach_pair` + `ck_intake_consent_type_pair`. A link that is entirely absent on an attached audio intake is caught at commit by `check_intake_invariants()` (section 6.1). |
| `timeline_events` → visit | event without visit | Intended generally; OPD types require a visit (`ck_evt_opd_needs_visit`) |
| `documents` → visit | document without visit | Intended |
| events `document_id` / `supersedes`; all `consultation_notes` FKs | — | Partner columns are NOT NULL, so the check always runs |

---

## 5. One-to-one relationships

| Relationship | Enforced by |
|---|---|
| Intake ↔ transcription job | `uq_tj_intake UNIQUE (intake_id)` (at most one) + intake-invariant trigger (at least one where required) |
| Job ↔ transcript event | `uq_tj_event UNIQUE (transcript_event_id)` |
| Job ↔ draft | `uq_tj_draft UNIQUE (draft_id)` |
| Draft ↔ committed event | `uq_drafts_committed UNIQUE (committed_event_id)` |
| Intake ↔ patient consent event created from it | `uq_intake_consent_event UNIQUE (consent_event_id)` (at most one); **exactly one** for every attached audio intake and **none** for document intakes (section 6.1, `ck_intake_document_no_consent`) |
| Signed note ↔ event | `consultation_notes.event_id` PRIMARY KEY |
| Signed note ↔ draft | `uq_notes_draft UNIQUE (draft_id)` |
| Signed note ↔ signed HTML document | `uq_notes_document UNIQUE (document_id)` |
| Event ↔ event it supersedes | `uq_evt_supersedes UNIQUE (supersedes_event_id)` — the single stored "replaces" link (0 duplicates in data) |
| One **current** note per visit | Partial unique index `uq_one_current_note` (`event_status = 'approved'`) |

UNIQUE allows many NULLs, so every link stays optional where the design says optional. Event → document is intentionally **many-to-one**.

---

## 6. Triggers

All trigger functions are `LANGUAGE plpgsql`. They are created **after** data loading (section 12); because creating a trigger does not re-check existing rows, the reconciliation step runs the intake invariant explicitly over all rows.

### 6.1 Intake and job invariants (deferred, checked at commit)

The rule, derived from the code (`intake_audio()`, `register_patient()` and `_attach_intake()` in `routes/platform.py`; `submit_transcription()` in `services/transcription.py`):

| Intake | Rule |
|---|---|
| `kind = 'document'` | Never has a job. Never has a consent event (`ck_intake_document_no_consent`; `_attach_intake()` creates no consent event for documents, `platform.py:313-319`). |
| `kind = 'audio'`, `status = 'failed'` | May have no job (the code rejects some uploads — 422/415/413, or 402 no credits — **before** the job row is committed). |
| `kind = 'audio'`, status `pending` / `running` / `ready` | Exactly one job (UNIQUE gives ≤ 1; the trigger gives ≥ 1). |
| `status = 'ready'` | Its job is `succeeded`. |
| Attached | The job's `patient_id` / `encounter_id` equal the intake's attached patient / visit. |
| `kind = 'audio'` and attached | **Must** have a linked consent event (`_attach_intake()` always creates one for audio, `platform.py:320-328`). |
| Has a consent event | That event is a `consent` event of the attached patient and visit (also enforced by `fk_intake_consent`) and its `payload.granted` is `true`. |

The audio consent requirement is checked here, at commit, rather than by a CHECK: `_attach_intake()` sets the attachment and the consent link in one transaction, but an ORM flush in between (for example the auto-flush before `add_event()` queries) could write one before the other, and an ordinary CHECK would fail at that intermediate flush.

```sql
CREATE FUNCTION check_intake_invariants(p_intake varchar) RETURNS void LANGUAGE plpgsql AS $$
DECLARE i intake_captures%ROWTYPE; j transcription_jobs%ROWTYPE; has_job boolean;
BEGIN
  IF p_intake IS NULL THEN RETURN; END IF;
  SELECT * INTO i FROM intake_captures WHERE id = p_intake;
  IF NOT FOUND THEN RETURN; END IF;                   -- deleted together (demo reset); FKs cover orphans
  SELECT * INTO j FROM transcription_jobs WHERE intake_id = p_intake;   -- at most one (uq_tj_intake)
  has_job := FOUND;
  IF i.kind = 'document' THEN
    IF has_job THEN RAISE EXCEPTION 'Document intake % must not have a transcription job', p_intake; END IF;
    IF i.consent_event_id IS NOT NULL THEN                -- also ck_intake_document_no_consent
      RAISE EXCEPTION 'Document intake % must not have a consent event', p_intake;
    END IF;
    RETURN;
  END IF;
  -- Audio from here on.
  IF i.attached_patient_id IS NOT NULL AND i.consent_event_id IS NULL THEN
    RAISE EXCEPTION 'Attached audio intake % has no linked consent event', p_intake;
  END IF;
  IF i.consent_event_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM timeline_events e
        WHERE e.id           = i.consent_event_id
          AND e.type         = 'consent'
          AND e.patient_id   = i.attached_patient_id
          AND e.encounter_id = i.attached_encounter_id
          AND (e.payload ->> 'granted') = 'true') THEN
    RAISE EXCEPTION 'Consent event for intake % is not a granted consent of the same patient and visit', p_intake;
  END IF;
  IF NOT has_job THEN
    IF i.status <> 'failed' THEN
      RAISE EXCEPTION 'Audio intake % (status %) has no transcription job', p_intake, i.status;
    END IF;
    RETURN;
  END IF;
  IF i.status = 'ready' AND j.job_status <> 'succeeded' THEN
    RAISE EXCEPTION 'Intake % is ready but its job is %', p_intake, j.job_status;
  END IF;
  IF i.attached_patient_id IS NOT NULL
     AND (j.patient_id IS DISTINCT FROM i.attached_patient_id OR j.encounter_id IS DISTINCT FROM i.attached_encounter_id) THEN
    RAISE EXCEPTION 'Intake % is attached but its job is not linked to the same patient and visit', p_intake;
  END IF;
END $$;

CREATE FUNCTION trg_intake_invariants() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM check_intake_invariants(NEW.id); RETURN NULL; END $$;

CREATE FUNCTION trg_job_invariants() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('UPDATE','DELETE') THEN PERFORM check_intake_invariants(OLD.intake_id); END IF;
  IF TG_OP IN ('INSERT','UPDATE') THEN PERFORM check_intake_invariants(NEW.intake_id); END IF;
  RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER ct_intake_invariants AFTER INSERT OR UPDATE ON intake_captures
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_intake_invariants();
CREATE CONSTRAINT TRIGGER ct_job_invariants AFTER INSERT OR UPDATE OR DELETE ON transcription_jobs
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_job_invariants();

-- A later change to a linked consent event (e.g. payload.granted edited to false) re-checks its intake.
CREATE FUNCTION trg_consent_event_invariants() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM check_intake_invariants(c.id) FROM intake_captures c WHERE c.consent_event_id = OLD.id;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER ct_consent_event_invariants AFTER UPDATE ON timeline_events
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.type = 'consent')
  EXECUTE FUNCTION trg_consent_event_invariants();
```

Deleting a linked consent event is already blocked by `fk_intake_consent` (NO ACTION, checked at commit).

**Tests for the consent invariant (B2):**

| Case | Expected |
|---|---|
| Attach an audio intake: consent event + `consent_event_id` + `consent_event_type = 'consent'` + attachment + job patient/visit, all in one transaction, in any flush order | Commit succeeds |
| Attach a document intake (no consent fields) | Commit succeeds |
| Unattached audio intake (pending / running / ready / failed) without a consent link | Commit succeeds |
| Attached audio intake with `consent_event_id` NULL | Commit fails (`check_intake_invariants`) |
| Document intake with a `consent_event_id` | Rejected (`ck_intake_document_no_consent`) |
| Link pointing to a `transcript` event of the same visit | Commit fails (`fk_intake_consent`, type column) |
| Link pointing to a consent event of another visit or patient | Commit fails (`fk_intake_consent`) |
| Link pointing to a consent event with `granted: false` | Commit fails (`check_intake_invariants`) |
| Linked consent event later updated to `granted: false` | Commit fails (`ct_consent_event_invariants`) |
| Linked consent event deleted | Commit fails (`fk_intake_consent`) |

### 6.2 Intake consent and attachment freeze

```sql
CREATE FUNCTION trg_intake_freeze() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.consent_event_id IS NOT NULL AND
     (NEW.consent_given, NEW.consent_by_user_id, NEW.consent_by_name, NEW.consent_at, NEW.consent_event_id, NEW.consent_event_type)
     IS DISTINCT FROM
     (OLD.consent_given, OLD.consent_by_user_id, OLD.consent_by_name, OLD.consent_at, OLD.consent_event_id, OLD.consent_event_type) THEN
    RAISE EXCEPTION 'Consent for intake % is fixed once linked to the patient consent event', OLD.id;
  END IF;
  IF OLD.attached_patient_id IS NOT NULL AND
     (NEW.attached_patient_id, NEW.attached_encounter_id, NEW.attached_at)
     IS DISTINCT FROM (OLD.attached_patient_id, OLD.attached_encounter_id, OLD.attached_at) THEN
    RAISE EXCEPTION 'Intake % is already attached to a patient', OLD.id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER intake_freeze BEFORE UPDATE ON intake_captures FOR EACH ROW EXECUTE FUNCTION trg_intake_freeze();
```

### 6.3 Signed-note protection

```sql
CREATE FUNCTION trg_notes_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('DELETE','TRUNCATE') THEN
    IF (SELECT environment FROM deployment_info) = 'demo' THEN
      IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NULL; END IF;
    END IF;
    RAISE EXCEPTION 'Signed notes cannot be deleted (%)', TG_OP;
  END IF;
  -- UPDATE: only event_status may change, and only approved -> superseded (the cascade from the event)
  IF (to_jsonb(NEW) - 'event_status') IS DISTINCT FROM (to_jsonb(OLD) - 'event_status')
     OR NOT (OLD.event_status = 'approved' AND NEW.event_status = 'superseded') THEN
    RAISE EXCEPTION 'Signed note % can only change from approved to superseded', OLD.event_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER notes_guard_row  BEFORE UPDATE OR DELETE ON consultation_notes FOR EACH ROW       EXECUTE FUNCTION trg_notes_guard();
CREATE TRIGGER notes_guard_stmt BEFORE TRUNCATE         ON consultation_notes FOR EACH STATEMENT EXECUTE FUNCTION trg_notes_guard();
```

A similar guard on approved `consult_note` event payloads is **phase-2 hardening** (the approval code sets `document_id` on the new event within the same transaction, which needs careful testing first).

### 6.4 Audit append-only (environment-aware)

```sql
CREATE FUNCTION trg_audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('DELETE','TRUNCATE') AND (SELECT environment FROM deployment_info) = 'demo' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NULL; END IF;   -- demo reset / purge only
  END IF;
  RAISE EXCEPTION 'audit_entries is append-only (%)', TG_OP;
END $$;
CREATE TRIGGER audit_guard_row  BEFORE UPDATE OR DELETE ON audit_entries FOR EACH ROW       EXECUTE FUNCTION trg_audit_guard();
CREATE TRIGGER audit_guard_stmt BEFORE TRUNCATE         ON audit_entries FOR EACH STATEMENT EXECUTE FUNCTION trg_audit_guard();
```

Audit rows can **never** be updated in any environment; they can be deleted only in a database marked `demo`.

**As built (Phase 5, `alembic/sql/0011_audit_integrity.sql`).** The marker is the hospital's `tenants.environment` rather than a `deployment_info` table: `UPDATE` and `TRUNCATE` are refused always, `DELETE` unless the environment is explicitly `'demo'` (a missing or unreadable `tenants` row refuses it). A new hospital's environment is set from `MEDIBYTES_ENV`; an existing one is never flipped, and a start-up whose `MEDIBYTES_ENV` conflicts with it is refused. `audit_entries` also carries a per-hospital SHA-256 hash chain (`seq`, `prev_hash`, `row_hash`; unique on `(tenant_id, seq)`), written under `pg_advisory_xact_lock`. Rows written before it are *legacy, unchained*: not backfilled, but summarised by a baseline digest that the first chained row's `prev_hash` carries. `app/audit_chain.py` verifies the chain (Admin `GET /api/audit/verify`, `python -m app.audit_verify`) and signs/checks checkpoints with `AUDIT_CHECKPOINT_KEY`, which stay outside the database and the repository. The application login holds only `SELECT` and `INSERT` on `audit_entries` (plus `DELETE` for the demo login).

### 6.5 `deployment_info` is immutable

```sql
CREATE FUNCTION trg_deployment_info_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'deployment_info cannot be changed after creation (%)', TG_OP; END $$;
CREATE TRIGGER deployment_info_guard_row  BEFORE UPDATE OR DELETE ON deployment_info FOR EACH ROW       EXECUTE FUNCTION trg_deployment_info_guard();
CREATE TRIGGER deployment_info_guard_stmt BEFORE TRUNCATE         ON deployment_info FOR EACH STATEMENT EXECUTE FUNCTION trg_deployment_info_guard();
```

### 6.6 Production deletion protection (all application tables)

No normal (non-demo) code path deletes rows: in the current code the only deletions are in `seed.py` (`_clear()`, `purge_legacy_cohort()`, `purge_patients_except()`) and `credits.reset()`, all demo/test operations. A production database therefore refuses every `DELETE` and `TRUNCATE`.

```sql
CREATE FUNCTION trg_block_delete_in_production() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- A missing marker row is treated as production (fail safe).
  IF COALESCE((SELECT environment FROM deployment_info), 'production') <> 'demo' THEN
    RAISE EXCEPTION '% on % is not allowed in a production database', TG_OP, TG_TABLE_NAME;
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NULL;                                         -- TRUNCATE (statement level)
END $$;

-- Installed by the migration owner (Alembic), from a fixed list; identifiers quoted with %I.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'users','patients','encounters','documents','llm_calls','timeline_events','drafts',
    'intake_captures','transcription_jobs','consultation_notes','audit_entries',
    'tasks','alerts','document_requests','investigation_requests','referrals','bill_line_items',
    'claim_reviews','credit_account','credit_ledger','tariff_items','f06_reconciliation_decisions',
    'integration_syncs','outbound_messages'] LOOP
    EXECUTE format('CREATE TRIGGER prod_no_delete_row BEFORE DELETE ON %I FOR EACH ROW EXECUTE FUNCTION trg_block_delete_in_production()', t);
    EXECUTE format('CREATE TRIGGER prod_no_truncate BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION trg_block_delete_in_production()', t);
  END LOOP;
END $$;
```

- **Coverage of all 25 tables:** the 24 tables above use this trigger; `deployment_info` (the 25th) is covered by its own stricter guard (6.5), which refuses changes in every environment.
- `audit_entries` and `consultation_notes` keep their own guards (6.3, 6.4) as well; in a demo database all guards allow deletion, so demo reset and purge are unaffected.
- **Limits (stated, not hidden):** a row-level DELETE trigger does not fire for a DELETE that matches no rows (nothing is deleted). A table owner or superuser can disable triggers (`ALTER TABLE … DISABLE TRIGGER`, `session_replication_role = replica`); the protection therefore relies on the production application login **not** being the owner or a superuser (section 11). It does not protect files on disk (section 10).

---

## 7. OPD transcription section validation

- The MediBytes API returns six sections in `transcription_jobs.note_content`: `present_illness`, `examination_findings`, `previous_diagnosis`, `plan_of_management`, `diet_instructions`, `general_instructions`.
- **Rule:** whenever `note_content` exists, it is a JSON object (`ck_tj_note_json`) and all six keys exist **as JSON strings** (`ck_tj_six_sections`). A succeeded job must have `note_content` (`ck_tj_succeeded_note`).
- **Why `COALESCE(…, false)` is required:** for a missing key, `->` returns SQL NULL, `jsonb_typeof(NULL)` is NULL and `NULL = 'string'` is NULL. An `AND` chain with no false term stays NULL, and PostgreSQL treats a CHECK that evaluates to NULL as satisfied — without the `COALESCE`, `{"present_illness": "x"}` would be accepted. With it, an unknown result becomes `false` and the row is rejected. Wrong types (number, object, array, JSON `null`) evaluate to `false` and are rejected either way.
- Checking the JSON *type* matters: `->>` alone turns a number or object into text and would let it pass.
- **Empty sections are allowed:** `jsonb_typeof('""') = 'string'`. In the existing data, 26 of 32 `previous_diagnosis` values are empty.
- Scope: every feature uses the same API, so the rule applies to all jobs. All 32 succeeded jobs (F1, F2, F3, F4, F11) satisfy it; no queued/failed job has `note_content`.
- If `note_content` is not valid JSON, the row is rejected. PostgreSQL evaluates CHECK constraints in name order, so `ck_tj_note_json` normally rejects it first as a check violation; if `ck_tj_six_sections` were reached, its `::jsonb` cast would raise a data error instead. Either way the row is not stored.
- **No generated section columns in phase 1.** Sections are readable with `note_content::jsonb ->> 'present_illness'`.
- Segment ids `seg_1`…`seg_6` map to these positions (`note_segments()`, `services/medibytes_note.py`); empty sections are skipped without renumbering. Nothing is stored for segments in phase 1.
- The signed OPD note itself is unchanged (10 history headings). Whether exam / plan / diet should appear is **[D6]**.

**Tests for `ck_tj_six_sections` (B2; not yet run)**

| Case | `note_content` | Expected |
|---|---|---|
| All six keys, non-empty strings | `{"present_illness":"a", …all six…}` | Accepted |
| All six keys, empty strings | all six `""` | Accepted |
| Six keys plus an extra key | all six + `"extra":"x"` | Accepted |
| Queued job, no content | SQL NULL, `job_status = 'queued'` | Accepted |
| Empty object | `{}` | Rejected |
| One key missing (six separate cases, one per key) | five of the six keys | Rejected |
| Only one key present | `{"present_illness":"x"}` | Rejected |
| Key present as JSON null | `"present_illness": null` | Rejected |
| Number value | `"present_illness": 5` | Rejected |
| Object value | `"present_illness": {"t":"x"}` | Rejected |
| Array value | `"present_illness": ["x"]` | Rejected |
| JSON array instead of object | `[]` | Rejected (`ck_tj_note_json`) |
| JSON null literal | the string `null` | Rejected (`ck_tj_note_json`) |
| Wrong key case | `"Present_Illness"` instead of `present_illness` | Rejected |
| Succeeded job without content | SQL NULL, `job_status = 'succeeded'` | Rejected (`ck_tj_succeeded_note`) |
| Invalid JSON | `{"present_illness":` | Insert fails. PostgreSQL evaluates CHECK constraints in name order, so `ck_tj_note_json` normally rejects it as a check violation before the `::jsonb` cast in `ck_tj_six_sections` could raise a data error. The test asserts failure, not the error class. |

---

## 8. Relative file paths and backend containment

**Storage**
- Paths are stored **relative to `UPLOADS_DIR`** with forward slashes: `notes/evt_ab12cd34ef56.html`, `intake/itk_ab12cd34ef56/recording.webm`.
- `documents.path` keeps its column name. `''` remains allowed because `new_document(path="")` (`services/ocr.py`) writes it and one existing lab-report row has it.
- **Hashes:** SHA-256 and size are computed from the bytes in memory when a file is written; existing files are hashed at migration; `file_verified_at` records the last successful re-check.

**SQL patterns — executed on PostgreSQL 18.7** (`standard_conforming_strings = on`, so `'\.'` reaches the regex engine as a literal dot)

| Pattern | Accepted | Rejected |
|---|---|---|
| `documents.path` | `notes/evt_ab12cd34ef56.html`, `intake/itk_ab12cd34ef56/recording.webm`, `seed/lab.svg`, `a/b/c.d`, `''`, `NULL`, `notes/.hidden` | `/etc/passwd`, `/notes/x.html`, `C:/x/y.html`, `c:x/y.html`, `C:\x\y.html`, `\\server\share\x.html`, `notes\evt.html`, `../x.html`, `notes/../x.html`, `notes/..`, `notes/.`, `notes/./x.html`, `notes/.../x.html`, `notes/...`, `notes/evt.`, `notes./x.html`, `notes/a./b.html`, `notes//x.html`, `notes/`, `notes`, `evt.html`, `notes/evt .html`, `notes/evt.html:stream`, `notes/%2e%2e/x`, embedded or trailing newline, 257-character path |
| `intake_captures.storage_path` | `intake/itk_ab12cd34ef56/recording.webm`, `…/a.b.c`, 80-character name, `…/.hidden` | `…/..`, `…/.`, `…/...`, `…/rec.`, `…/`, `…//rec.webm`, `…/a/b.webm`, upper-case or 11-character `itk` id, `/intake/…`, `C:/intake/…`, `intake\itk…\rec.webm`, `…/../../x`, trailing newline, 81-character name |

**Optional tightening (not a blocker):** names beginning with a dot (`.hidden`) are accepted; they cannot escape the folder. Preferred fix: strip leading dots in the backend filename cleaner (no SQL change). A SQL alternative, `AND path !~ '(^|/)\.'`, has not been executed and would be added to the PostgreSQL test suite first.

**Backend containment (required; SQL is only a second layer).** One helper module:
1. **Write:** the server chooses every name (already true: `intake.create()` cleans names inside a fresh `itk_` folder; notes use `notes/<event id>.html`). Additionally reject `.`, `..`, empty names and Windows reserved names (`CON`, `NUL`, `AUX`, `COM1`–`9`, `LPT1`–`9`). Store the relative path with forward slashes:
   ```python
   rel = abs_path.relative_to(ROOT)
   stored = rel.as_posix()
   ```
   **Never convert through `str()` before storage:** on Windows `str(rel)` is `notes\evt_….html`, and `PurePosixPath(str(rel))` keeps the backslash. (The earlier form `PurePosixPath(abs.relative_to(ROOT)).as_posix()` was checked on Python 3.11.9 / win32 and does work; `rel.as_posix()` is preferred only because it is simpler and says what it does.)
2. **Read:** reject anything failing the SQL pattern, absolute, with a drive letter or backslash, or with a dot-only segment; then `p = (ROOT / rel).resolve()`; require `p.is_relative_to(ROOT)` and `p.is_file()`; serve `p`. `ROOT = settings.uploads_dir.resolve()` is computed once at startup. On Python 3.11 (the version in use) `resolve()` follows symbolic links and junctions, and Windows path comparison is case-insensitive.
3. **Serve by record id** after a permission check; clients never supply paths.
4. **OS permissions:** only the application account may write to `UPLOADS_DIR`. (A check cannot defend against someone who can already write inside the folder, and there is a small time gap between checking and opening.)

**Tests for path conversion (B1 unit tests; run on Windows and on the deployment OS)**

| Case | Expected |
|---|---|
| `ROOT/notes/evt_ab12cd34ef56.html` | `notes/evt_ab12cd34ef56.html` |
| `ROOT/intake/itk_ab12cd34ef56/recording.webm` (nested) | `intake/itk_ab12cd34ef56/recording.webm` |
| Any stored result | contains no `\`; matches the section 8 SQL pattern for its table |
| Round trip | `(ROOT / stored).resolve() == abs_path.resolve()` |
| Root spelled with different letter case on Windows | Still relative (Windows comparison ignores case); result uses `/` |
| Path outside `ROOT` | `relative_to` raises; nothing stored |
| Helper source | Contains no `str(rel)` / `PurePosixPath(str(…))` on the storage path (review check) |

---

## 9. Consent handling and intake attachment

| Stage | Authoritative record | Notes |
|---|---|---|
| Before registration | `intake_captures` consent columns | `intake_audio()` rejects audio without consent. No patient exists yet. |
| At registration (audio intake) | `_attach_intake()` does all of this **in one transaction**: creates the consent event from the intake row; sets `consent_event_id` **and** `consent_event_type = 'consent'`; sets `attached_patient_id`, `attached_encounter_id`, `attached_at`; sets the job's `patient_id` and `encounter_id`. | Checked at commit: `fk_intake_consent` (a `consent` event of the same patient and visit) and the intake-invariant trigger (a link **must exist** for every attached audio intake; `granted = true`; job linkage). |
| At registration (document intake) | `_attach_intake()` creates a `documents` row; **no consent event** is created or linked. | `ck_intake_document_no_consent`. |
| After registration | **The consent timeline event** | `require_consent()` (`services/approval/f01_consent.py`) and `GET /patients/{id}/consents` read it — **unchanged**. |
| Recording for an existing patient | Consent event only (`POST /patients/{id}/consents`) | No intake involved. |

- Once linked, the intake's consent and attachment columns are frozen (trigger 6.2): the intake keeps the original consent record, the event is the clinical record, and they are linked rather than two independent copies.
- **PROVISIONAL [D10]:** the consent event keeps today's registration-time timestamp; the true consent time remains on the linked intake row.
- **Failed uploads:** when `submit_transcription()` rejects an upload before the job exists, the request's transaction is rolled back; the code must then record the `failed` intake row in a **new** transaction (the current code only writes the file).

---

## 10. Demo and production databases: reset, seeding and purge

**Rule: demo and production are separate databases** — different `DATABASE_URL`s and database logins. The manual-test SQLite data is migrated **only into a demo database** (**PROVISIONAL [D13]**). Production starts empty apart from `deployment_info` and real staff accounts **[D12]**.

**Existing behaviour (verified in code)**
- `POST /demo/reset` (`demo_reset()`, `routes/hospital.py:340`) has **no permission check**; it calls `reset_demo()` (deletes every patient, then **inserts demo data**) and `credits.reset()` (clears the credit ledger).
- `ensure_seed()` (`seed.py:793`) runs `reset_demo()` at **every startup** if `pat_ravi` is missing — which is always the case in a new production database, so without a guard it would seed demo patients into production.
- `purge_legacy_cohort()` (startup) and `purge_patients_except()` (used by `tests/test_patient_registration.py`) delete patients.
- `purge_patients_except()` deletes **files on disk before** its database deletes and commit (`seed.py:769-784`, commit at 789): if the database step fails, the files are already gone.
- Identity comes from the signed sign-in session (B4, database plan Phase 2): staff sign in with a password (Argon2id), and the middleware in `main.py` takes the acting user from the signed `mb_session` cookie, whose random session id must match an open, unexpired `user_sessions` row of an active user. `X-User-Id` is accepted only in the automated tests (`MEDIBYTES_ENV=test`, refused outside pytest); everywhere else it is ignored.

**Four locks — each protects only against specific operations**

The locks are layers, not interchangeable copies. No single lock prevents every kind of production reset.

| Lock | Layer | Prevents | Does **not** prevent |
|---|---|---|---|
| **1. `deployment_info` + database triggers** (6.3, 6.4, 6.5, 6.6) | **Database** | Any `DELETE` / `TRUNCATE` on the 24 tables with `trg_block_delete_in_production` when the marker is `production` (or missing); any change to `deployment_info` in **every** environment (6.5). Triggers fire for every login and every code path; only a login that can disable triggers (the table owner or a superuser) can get around them. | Inserts (demo seeding into production); file deletion; an owner or superuser disabling triggers. |
| **2. `MEDIBYTES_DEMO=1` + startup comparison** | **Application** | Registration of `/demo/reset`; running `ensure_seed()`, `reset_demo()`, `purge_legacy_cohort()`, `purge_patients_except()` and `credits.reset()`; therefore demo **seeding** and demo-only operations. At startup the app compares the setting with `deployment_info` and **refuses to start** on a mismatch. | Arbitrary SQL `DELETE` / `TRUNCATE` issued by other code or tools. It is the **only** lock that prevents demo seeding. |
| **3. Production login privileges** (section 11) | **Database** | `DELETE` / `TRUNCATE` on all 25 tables, and DDL on the application schema (no ownership, no `CREATE` on any schema), for `medibytes_app`. | Operations by other logins (owner, superuser); inserts; file deletion. |
| **4. Route permission on `/demo/reset`** **[D11]** | **Application — authorization** | Calls to the route by users whose role lacks the permission. Since B4 the acting user comes from the signed sign-in session, so the check cannot be bypassed by naming another user in `X-User-Id`. | Startup paths (`ensure_seed()`, purges); arbitrary SQL. |
| **Filesystem** (not a database lock) | **Application + OS** | `purge_patients_except()` deletes files only **after** the database commit succeeds (B1); only the application account can write to `UPLOADS_DIR` (section 8). | — |

**Requirements derived from the above (part of B1 / section 11)**
1. `medibytes_app` has **no `DELETE` or `TRUNCATE` on any of the 25 tables** (no production code path deletes rows).
2. `trg_block_delete_in_production` (6.6) on the 24 tables, plus the `deployment_info` guard (6.5); a missing marker counts as production.
3. `deployment_info.environment` is set once by the migration owner; the migration requires an explicit value and **defaults to `production`**; the application login has SELECT only.
4. `ensure_seed()` and `purge_legacy_cohort()` run **only when `MEDIBYTES_DEMO=1`**; `/demo/reset`, `reset_demo()`, `purge_patients_except()` and `credits.reset()` likewise.
5. `purge_patients_except()` collects the file paths, commits the database deletion, and only then deletes the files. If the commit fails, no file is touched; if a file deletion fails after commit, the orphan is logged for clean-up.
6. Since B4 the acting user comes from the signed session, so lock 4 is a security boundary. `X-User-Id` is ignored outside the automated tests. `X-Patient-Id` only names the open patient and is chosen by the browser, so it stays **untrusted**. Since database plan Phase 3, every by-id record (drafts, alerts, referrals, tasks, discharge print, document and investigation requests, lab review, events) must belong to that patient, or the route answers 404 exactly as for an unknown id; this prevents wrong-patient actions and id probing, but any signed-in user may still open any registered patient, so it is **not** care-team confidentiality (a separate decision). Since Phase 4 the database side is proved with the real application login (`app/db_roles.py`, `tests/test_phase4_rls.py`): the app runs as a non-superuser, no-`BYPASSRLS`, non-owner login (`DATABASE_URL`), migrations run as the owner (`MIGRATION_DATABASE_URL`), and production refuses to start otherwise.

**Safeguard tests (B2 / B3)** — each lock is tested only against what it is designed to prevent. Database tests connect as the real **`medibytes_app`** login, never as the owner or a superuser (those bypass privileges, and can bypass triggers).

| # | Lock tested | Setup | Action | Expected |
|---|---|---|---|---|
| T1 | 1 (triggers) | Production-marked test DB; a test login that **has** DELETE/TRUNCATE grants (so privileges don't mask the result) and SELECT on `deployment_info`, but is not owner/superuser | `DELETE` one row on each of the 24 tables; `TRUNCATE … CASCADE` on each of the 24 tables | Every statement refused by `trg_block_delete_in_production`. (A plain `TRUNCATE` without `CASCADE` on a table that other tables reference fails first with PostgreSQL's foreign-key error, before any BEFORE TRUNCATE trigger runs, so it would not test the trigger.) |
| T2 | 1 (triggers) | Same DB, marker row absent (fresh schema before insert) | `DELETE` on `patients` | Refused (missing marker = production) |
| T3 | 1 (6.5) | Production-marked DB | `UPDATE` / `DELETE` / `TRUNCATE` on `deployment_info` | Refused |
| T4 | 3 (privileges) | Production-marked DB, connected as `medibytes_app` | `DELETE` / `TRUNCATE` on each of the 25 tables | Refused with permission denied |
| T5 | 3 (privileges) | Same login | `SELECT`, `INSERT`, `UPDATE` on application tables; `INSERT`/`UPDATE` on `deployment_info` | First three allowed; `deployment_info` writes refused |
| T6 | 2 (demo guard) | Empty production-marked DB, `MEDIBYTES_DEMO` unset | Start the application | Starts; **no demo data** inserted (no `pat_ravi`, no seeded encounters, events, drafts or demo audit entries); `/demo/reset` returns 404 (not registered) |
| T7 | 2 (startup comparison) | Production-marked DB, `MEDIBYTES_DEMO=1` | Start the application | Refuses to start |
| T8 | 2 (startup comparison) | Demo-marked DB, `MEDIBYTES_DEMO` unset | Start the application | Refuses to start |
| T9 | Demo behaviour | Demo-marked DB, `MEDIBYTES_DEMO=1`, `medibytes_app_demo` | `POST /demo/reset` (as an allowed role); `purge_patients_except()` | Both succeed; data reseeded; audit `UPDATE` still refused |
| T10 | Filesystem | Demo DB; force the database step of `purge_patients_except()` to fail (e.g. inject an exception before commit) | Run the purge | Transaction rolled back; every file's SHA-256 identical before and after |
| T11 | Filesystem | Demo DB; normal purge | Run the purge | Files deleted only after commit; rows and files of kept patients untouched |
| T12 | 4 (route) | Demo DB | `POST /demo/reset` with a spoofed `X-User-Id` of an allowed role and no session | Refused (401) since B4; before B4 the call succeeded. Covered by `test_phase2_auth.py::test_outside_test_mode_x_user_id_is_ignored` |
| T13 | 4 (route), part of B4 | Demo DB with real authentication | Same request from an authenticated user without the permission, and with a forged header | Refused (403 / 401). Covered by `test_phase2_auth.py` (signed-in Nurse with `X-User-Id` of the Admin; roles through real sessions) |

**Making reset and purge work on PostgreSQL (demo only)**
- `_clear()`, `purge_legacy_cohort()` and `purge_patients_except()` each commit **once**, at the end. Deferred foreign keys are checked at that commit, so the existing deletion order works.
- Required code changes:
  - register `intake_captures` and `consultation_notes` with the existing `@resettable` decorator;
  - both purge functions must delete intakes by `attached_patient_id` (their generic loop only finds columns named `patient_id`);
  - `purge_patients_except()` must read attachment from the table, not `meta.json`.
- The audit, signed-note and production deletion guards (6.3, 6.4, 6.6) allow deletion only because the database is marked `demo`.
- File deletion stays inside the existing `resolve().is_relative_to(uploads_dir)` check in `purge_patients_except()`, and moves to after the commit (requirement 5 above).

---

## 11. Security: permissions and responsibilities

**Database logins**

| Login | Rights |
|---|---|
| `medibytes_migrator` | Owns the schema; used only by migrations; inserts `deployment_info`; installs triggers. |
| `medibytes_app` | `SELECT, INSERT, UPDATE` on the 24 application tables; `SELECT` only on `deployment_info`. **No `DELETE` or `TRUNCATE` on any of the 25 tables.** No DDL: no `CREATE` on any schema, no `TRIGGER` or `REFERENCES` privilege, and `TEMPORARY` revoked on the database (`REVOKE TEMPORARY ON DATABASE … FROM PUBLIC`, then not granted); **not** the owner of any table and **not** a superuser (owners and superusers can bypass triggers). |
| `medibytes_app_demo` | As `medibytes_app` **plus `DELETE`** on the tables reset and purge touch. Exists only in the demo database. |
| `medibytes_readonly` | `SELECT` for reporting. |

Phase 4 (decided): `medibytes_migrator` is the owner (`MIGRATION_DATABASE_URL`); `medibytes_app` is the runtime login (`DATABASE_URL`) and **has no `DELETE` or `TRUNCATE`**; the demo reset, demo seed and purge run only as `medibytes_app_demo` on a demo database. The production application refuses to start if its login could delete or bypass row-level security (`app/db_roles.py`). `tenants` has row-level security too (migration 0010). Credentials are generated and managed by the deployment administrator and never committed.

General: `REVOKE ALL ON SCHEMA public FROM PUBLIC`; `scram-sha-256` password authentication; TLS (`verify-full`) whenever the database is not on the same host; credentials only in environment configuration, never in code.

**Responsibilities by protection layer**

| Layer | Enforces |
|---|---|
| **Database** | Valid values and shapes (keys, CHECKs); same-patient / same-visit links; typed links (consent, consult note); one current note per visit; single stored supersede link; intake/job/consent invariants (deferred triggers); append-only audit; immutable signed notes; immutable `deployment_info`; production deletion block (6.6); least-privilege logins. |
| **Application (backend API)** | Input validation (Pydantic, including trimmed non-blank `name` / `sex`, section 14); demo guard `MEDIBYTES_DEMO` and startup comparison (section 10); MRN allocation with retry (section 14); safe error messages (no SQL details); SQL-injection prevention (below). |
| **Filesystem** | File-path containment and relative storage (section 8); purge deletes files only after the database commit (section 10); OS write permission on `UPLOADS_DIR` limited to the application account. |
| **Authentication / authorization** | Who is acting — the signed sign-in session (B4): password sign-in, `HttpOnly` / `SameSite=Strict` cookie holding only a session id checked against `user_sessions` on every request, 8-hour absolute expiry, revoked on logout / password change / deactivation, CSRF header on writes, sign-in throttling. What they may do — `require()` permissions, a security boundary since B4. Which patients they may open **[D1]**. |

**SQL-injection prevention (application rules)**
1. **All SQL values are bound parameters**: ORM expressions, `bindparam()`, or `text()` with named parameters and a parameters dictionary — e.g. `db.execute(text("UPDATE timeline_events SET occurred_at = :t WHERE id = :id"), {"t": t, "id": event_id})`, as `seed.py:744` already does. Such `text()` calls are **permitted**.
2. **Never build SQL with values** by concatenation, f-strings, `%` or `.format()`.
3. **Identifiers** (table names, column names, sort direction) cannot be bound. They must come from a fixed allow-list or trusted model metadata and be quoted with SQLAlchemy's identifier quoting (in PL/pgSQL DDL, `format('%I', …)` as in 6.6).
4. **DDL only in Alembic migrations.** The existing f-string DDL in `_ensure_sqlite_columns()` (`db.py:91,95`; identifiers from model metadata, so not injectable today) is retired with the move to Alembic.
5. **`exec_driver_sql()` only with constant SQL strings.**
6. **`LIKE` / `ILIKE` with user-supplied text** escapes `%`, `_` and the escape character (e.g. `column.like(pattern, escape="\\")` after escaping), so user text cannot widen a search. (The existing `Alert.dedupe_key.like(f"{KEY_PREFIX}%")` in `rules.py:389` uses a constant prefix and is safe.)
7. **CI check:** flags f-strings, `%` formatting, `.format()` or `+` concatenation inside `text(…)` and `exec_driver_sql(…)` arguments, and every new `exec_driver_sql` call, for review. It must **not** flag constant `text()` strings with named parameters (e.g. `seed.py:730`, `seed.py:744`).

**SQL-injection tests (B3)**
- There is no free-text patient search route today, so the test uses the routes that do take text: `POST /patients` with the names `'; DROP TABLE patients;--` and `Robert'); DROP TABLE patients; --` (these values reach the duplicate-name query and the insert), and `GET` patient routes with those strings as the patient id. Expected: registration succeeds as an ordinary patient (or the lookup returns 404); afterwards the `patients` table exists, no other row changed (row count +1 for the registration only, content hash of the other rows unchanged), and the stored name reads back byte-for-byte as plain text. If a search route is added later, the same test is repeated with `%` and `_`, which must match only literally.
- The CI check reports a planted `text(f"SELECT … {x}")` and the `db.py` pattern, and reports nothing for `seed.py:730` / `seed.py:744`.

---

## 12. Migration sequence

There are **no foreign-key cycles between tables**; the only cycle is the self-reference `timeline_events.supersedes_event_id`.

1. **Preconditions:** application stopped; B1 code prerequisites merged; source is a **copy** of the SQLite file (the original is never opened for writing).
   - **Data preflight on the SQLite copy (read-only).** Each count must be **0**, otherwise the migration stops before creating anything:

     | Check | Rule |
     |---|---|
     | Blank names | `patients` where `trim(name) = ''` |
     | Blank sex | `patients` where `trim(sex) = ''` |
     | Missing required values | `patients` where `allergies`, `problems` or `code_status` IS NULL |
     | Age out of range | `patients` where `age` < 0 or > 130 |
     | Duplicate MRNs | `mrn` values occurring more than once |
     | Missing consent links | attached audio intakes (meta `attached_to` set) for which exactly one matching consent event cannot be found (see section 13) |

     A non-zero count is reported for a person to resolve; the tool never edits, invents or skips data to make a count zero.
2. Create `deployment_info` and insert the environment (`demo` for the migrated manual-test data).
3. Create the other 11 phase-1 tables (keys, UNIQUE, NOT NULL, defaults — no CHECK, FK or trigger) in this order: `users`, `patients`, `encounters`, `documents`, `llm_calls`, `timeline_events`, `drafts`, `intake_captures`, `transcription_jobs`, `consultation_notes`, `audit_entries`; then the 13 other existing tables.
4. **Retry-safe load (stage → compare → insert new only):**
   1. **Run ledger** `migration.runs(run_id, source_file_sha256, started_at, finished_at, status, counts json)`. A run is refused if the source hash differs from the last successful run unless an explicit "new source" option is given and recorded.
   2. **Stage:** transform the source into `migration.stg_<table>` (same columns as the target, no constraints). All transformations happen here: placeholders → NULL, relative paths, exact-name user mapping, consent links (`consent_event_id` + `consent_event_type`), `consultation_notes` rows.
   3. **Classify by primary key:** `new`, `identical`, `different`, `extra` (in target, not in source). Compare `row_to_json(s)::text` with `row_to_json(t)::text` — the `json` type has no equality operator (`(s.*) IS DISTINCT FROM (t.*)` would fail), and `to_jsonb()` would reorder keys and hide differences.
   4. **Lock** each target table (`LOCK TABLE … IN SHARE ROW EXCLUSIVE MODE`).
   5. **Insert only `new` rows** (`INSERT … SELECT … WHERE NOT EXISTS`), oldest first by `created_at` so supersede links point backwards. The number inserted must equal the `new` count, otherwise abort. `ON CONFLICT DO NOTHING` may be used only as an extra guard, never as the comparison.
   6. **Any `different` or `extra` row:** record it in `migration.mismatches(run_id, table_name, pk, source_text, target_text)`, roll back that table's step, finish with a non-zero exit code. A person decides; the tool never overwrites.
   7. **Files:** a recorded hash that differs from the file on disk is a mismatch, never silently re-hashed.
5. Add every CHECK as `NOT VALID`, then `VALIDATE` each.
6. Add every FK (section 4) `NOT VALID`, then `VALIDATE`.
7. Create the non-unique indexes.
8. Create all triggers (section 6, including the production deletion trigger 6.6) **last**.
9. Run `SELECT check_intake_invariants(id) FROM intake_captures;` once (triggers do not re-check existing rows). Any exception — including an attached audio intake without a valid granted consent link — **fails the migration**.
10. Run the reconciliation checklist (section 16).
11. After sign-off, drop the `migration` schema.

For an **empty** test database, inline creation in the same order also works; no FK requires a forward reference.

---

## 13. SQLite and file data → PostgreSQL mapping

Counts are from a read-only copy of the manual-test database.

| Source | Target | Handling |
|---|---|---|
| `identity.USERS` + `SYSTEM_ACTORS` | `users` (5 rows) | `u_meera` "Dr. Meera Shah" (`doctor`), `u_arjun` "Dr. Arjun Rao" (`senior_doctor`), `u_kiran` "Dr. Kiran Patel" (`junior_doctor`), `u_anita` "Nurse Anita Rao" (`nurse`), `sys_hms` "Hospital system link" (`integration`, `is_person = false`). **No other users are created.** |
| Names stored in records | `*_user_id` columns | **Exact full-name match only.** In the data only "Dr. Meera Shah" → `u_meera` and "Nurse Anita Rao" → `u_anita` match. All other names keep their text with `user_id` NULL **[D15]**: "Dr. A. Nair", "Admissions clerk", "Laboratory", "Bedside monitor", "Infusion pump", "Nursing chart", "Urine meter", "Billing system (seeded)", "Demo input", "Demo seed", "Demo control", "Rules engine", "Escalation engine", "MediBytes Transcription API", "cached". |
| `patients` (6), `encounters` (10), `llm_calls` | same | As-is, after the patient data preflight (section 12, step 1) shows zero problems. |
| `documents` (13) | `documents` | 12 absolute Windows paths → relative; 1 `''` kept; hash/size recorded; missing files reported. |
| `timeline_events` (95) | same | **Payload copied byte-for-byte** (`json` type). |
| `drafts` (20) | same | `encounter_id` present on all rows. |
| 27 × `uploads/intake/itk_*/meta.json` | `intake_captures` | Path → relative; hash/size from the audio file; `consent_by` name → text (+ user id on exact match); `consent_at` parsed with `parse_hospital_datetime()`; `created_at` from the matching job (meta.json has no date); `fields` → `extracted_fields`; `preview` → `preview`. |
| meta `note_content` / `needs_review` | **not stored again** | Compared with the job's copy; differences reported. |
| meta `attached_to` (6) | `attached_patient_id` + `attached_encounter_id` (from the job's draft) + `attached_at` | |
| `transcription_jobs` (41; 27 with placeholders) | same | `intake:<id>` / `''` → NULL; the 6 attached jobs receive the real patient and visit. |
| Consent events (10: 6 from attachment, 4 from `POST /consents`) | unchanged; the 6 linked via `consent_event_id` + `consent_event_type` | **All 6 attached audio intakes must be linked.** A link is made only when exactly one event matches (patient, visit, `type = 'consent'`, `granted = true`, approver = consent name). If any required link is missing, ambiguous or invalid, **the migration fails**; consent events are never invented, and no intake is skipped. The 4 consent events from `POST /consents` stay unlinked (no intake involved). Document intakes get no link. |
| `consult_note` / `f1` events (7) | `consultation_notes` | 6 `opd_v2` + **1 legacy** (`format = 'legacy'`, no draft or document; event kept unchanged). `event_status` copied from the event: 4 approved, 3 superseded. The supersede chain is **not** copied — it stays only on `timeline_events`. |
| `audit_entries` (176) + the 13 other tables | same | Actor names mapped as above. |
| `uploads/notes/*.html` (12), intake audio files | stay in place | Hashes recorded. **Files are never moved or edited.** |
| Timestamps | copied unchanged | **PROVISIONAL [D8]** |

---

## 14. Compatibility requirements (F1–F13)

| Area | Requirement | Evidence |
|---|---|---|
| API responses | No column renames (`documents.path` kept). Payloads stored as `json` keep exact text. Intake jobs report `patient_id: null` instead of `"intake:…"`. | The frontend never uses `"intake:"`; no route returns `path`. |
| Hashes / fingerprints | Unaffected. | `context_hash()` and the F6 reconciliation fingerprint use `sort_keys=True`. |
| Status constraints | Must match every writer. | Drafts, events, encounters, jobs, intakes and documents checked against code and data — 0 violations across all features. |
| Document writers (F1, F2, F9, F11, F4) | Must write relative paths. | Section 15. |
| F12 / F13 | Read bills, events and tariffs unchanged. | Re-run the 26-case oracle on PostgreSQL. |
| S17 integration | `outbound_messages.payload` stays `json`, so bytes sent are unchanged. | |
| Approval writer | Mark the previous note superseded (event status, which cascades to the note) **before** inserting the new note row; the partial unique index cannot be deferred. | `approve_draft()` already supersedes before inserting. |
| Startup | `repair_event_order()` is SQLite-only (skipped on PostgreSQL). `ensure_seed()` and `purge_legacy_cohort()` run only when `MEDIBYTES_DEMO=1` (section 10). | `main.py` lifespan; `seed.py:793` |
| Patient registration — required fields | `mrn`, `name`, `age`, `sex` are already NOT NULL in the model and always supplied by every writer (`register_patient()`, `seed_start()`, `seed_rehearsal()`, test fixtures). `allergies`, `problems`, `code_status` are nullable in the model but every writer supplies a list / the default (`ingest.py:138,145` only assigns lists), so NOT NULL is safe in code; the data is confirmed by the preflight (section 12). | `models.py:11-19`; `platform.py:124-132`; `seed.py:136,628` |
| Patient registration — blank name / sex (**B1-A**) | Today `PatientCreate.name` (`min_length=2`) accepts two spaces, which `register_patient()` collapses to `""` (`platform.py:98`); `sex` (`min_length=1`) accepts `" "` and is not trimmed. SQLite stores these. With the `btrim(...) <> ''` CHECKs on PostgreSQL they would become an IntegrityError (**HTTP 500**). Requirement: Pydantic validators trim `name` (whitespace collapsed as today) and `sex`, and reject blank results with **HTTP 422**, before any database insert. The CHECKs stay as the second layer. This deliberately changes one current behaviour — whitespace-only names/sex now get 422 instead of creating a blank patient — and applies on SQLite too once B1 lands. | `platform.py:40-43, 98` |
| Patient registration — MRN race (**B1-B**) | `_next_mrn()` (`platform.py:90-92`) reads the highest `MB-n` and adds one. It is **not concurrency-safe**: two simultaneous registrations can compute the same MRN. On SQLite, which lets only one writer in at a time, a collision is more likely to surface as a "database is locked" error than as a stored duplicate, but nothing in the SQLite schema prevents a duplicate (the preflight checks for them). On PostgreSQL, `uq_patients_mrn` would turn it into a 500. Requirement: insert the patient inside a savepoint (`db.begin_nested()`); on a unique violation of `uq_patients_mrn`, recompute and retry (bounded, e.g. 5 attempts), then return HTTP 503 "please retry". This keeps the current `MB-n` format and gap-free numbering. A PostgreSQL sequence (initialised above the highest existing number) is the alternative; it can leave gaps after rollbacks, so choosing it needs team-lead agreement. The existing SQLite database is not altered (no unique index is added to it). So on SQLite the retry never triggers and today's behaviour is unchanged until cutover. The guarantee that simultaneous registrations get different MRNs applies on PostgreSQL. | `platform.py:90-92, 124-143` |
| Tests | The 45 test modules (`backend/tests/test_*.py`) assume SQLite `create_all`; the suite must also run on a PostgreSQL test database. | |
| **SQLite preparatory phase — deliberate behaviour changes** | B1 lands on SQLite before cutover. It changes behaviour in these stated ways, and no others: **(1)** `create_all` adds the new tables (`intake_captures`, `consultation_notes`, `users`, `deployment_info`) to whichever SQLite file the app opens, so B1 builds run only on fresh test databases or on **copies**, never on the preserved manual-test file. **(2)** On SQLite there is no `deployment_info` comparison: the marker is the `MEDIBYTES_DEMO` setting itself, and the startup comparison (section 10, T7/T8) applies only when the database is PostgreSQL. **(3)** `/demo/reset`, `ensure_seed()`, `purge_legacy_cohort()`, `purge_patients_except()` and `credits.reset()` need `MEDIBYTES_DEMO=1`. Today they always run: the frontend reset button (`frontend/src/components/Shell.tsx:76`), the test fixtures (`backend/tests/conftest.py:37,44`) and dev startup seeding all depend on them. Development, test and CI configurations must therefore set `MEDIBYTES_DEMO=1`; without it the reset button gets 404 and startup does not seed. **(4)** Whitespace-only `name` / `sex` gets 422 (row above). | `Shell.tsx:76`; `conftest.py:37,44`; `seed.py:793` |

**Registration tests (B3)**

| Case | Expected |
|---|---|
| `name = "  "` (two spaces) | HTTP 422, no rows written |
| `sex = " "` | HTTP 422, no rows written |
| Valid registration (`"  Asha   Rao "`, sex `" Female "`) | HTTP 200; stored `name = "Asha Rao"`, `sex = "Female"`; MRN `MB-n+1` |
| Two registrations submitted simultaneously (separate connections, PostgreSQL) | Both succeed with **different** MRNs, or one gets 503 after the retry limit; never a 500, never a duplicate |
| Seed (`seed_start()`, `seed_rehearsal()`) and test fixtures (`Patient(..., sex="F")` etc.) on PostgreSQL | Insert without constraint errors |

---

## 15. Code that will eventually need changes

| File | Function / area | Change |
|---|---|---|
| `backend/app/routes/platform.py` | `intake_audio()`, `intake_document()`, `intake_status()`, `register_patient()`, `_attach_intake()` | NULL instead of placeholders; intake row instead of meta.json; for audio, write `consent_event_id` **and** `consent_event_type` (required); for documents, no consent link; set the job's patient/visit; record a failed intake in its own transaction when the upload is rejected before the job exists. **Write order inside `_attach_intake()`:** the immediate CHECKs `ck_intake_consent_event`, `ck_tj_event_needs_visit` and `ck_tj_draft_needs_visit` run at every ORM flush, and `add_event()` / `create_draft()` can auto-flush. So set the intake's attachment columns and the job's `patient_id` / `encounter_id` **before** setting `consent_event_id`, `transcript_event_id` and `draft_id` (or wrap the steps in `with db.no_autoflush:`). |
| `backend/app/routes/platform.py` | `PatientCreate`, `register_patient()`, `_next_mrn()` | Trim `name`/`sex`, 422 when blank (B1-A); MRN insert in a savepoint with bounded retry on unique violation (B1-B). |
| `backend/app/services/intake.py` | `create()`, `load()`, `save()`, `_dir()` | Table-backed storage; relative path; hash/size; reject unsafe names (optional: strip leading dots). |
| `backend/app/services/transcription.py` | `submit_transcription()`, `get_intake_job()`, `list_jobs()`, status updates | Work with NULL patient on intake jobs; intake row inserted in the same session before the job's first commit. |
| `backend/app/services/ocr.py` | `new_document()`, file reader | Relative paths via the helper. |
| `backend/app/routes/documents.py` | File serving; upload | **Resolver with containment check** (none today). |
| `services/approval/f01_note_document.py`, `f02_note_document.py`, `f11_referral.py`; `routes/discharge.py`; `routes/progress_notes.py` | Document writers | Relative paths; hashes. |
| `backend/app/services/drafts.py` | `approve_draft()` and F1 after-hook | Write `consultation_notes` in the same transaction, in the correct order. |
| `backend/app/seed.py` | `_clear()`, `reset_demo()`, `purge_legacy_cohort()`, `purge_patients_except()`, `ensure_seed()`, seed `Document(...)` | `ensure_seed()` and `purge_legacy_cohort()` run only with `MEDIBYTES_DEMO=1`; include new tables; delete intakes by `attached_patient_id`; `purge_patients_except()` deletes files only after a successful commit; relative seed paths. |
| `backend/app/routes/hospital.py` | `demo_reset()` | Registered only in demo; permission check **[D11]** (a security boundary only after B4). |
| `backend/app/main.py` | `lifespan()` | Compare `MEDIBYTES_DEMO` with `deployment_info`; refuse to start on mismatch. |
| `backend/app/services/credits.py` | `reset()` | Demo only. |
| `backend/app/db.py`, `backend/app/config.py` | Engine, `init_db()`, `_ensure_sqlite_columns()`, settings | Alembic; PostgreSQL engine options; `MEDIBYTES_DEMO`. |
| `backend/app/models.py`, `backend/app/models_ext/` | Models | New models/columns; `drafts.encounter_id` NOT NULL; `@resettable` on new tables. |
| `backend/tests/` | Fixtures | Also run on PostgreSQL. |
| `backend/app/services/identity.py` | `USERS`, `SYSTEM_ACTORS` | Unchanged in phase 1; source of the `users` seed. |
| Migration tooling (new) | Data preflight; stage / compare / insert-new-only; mismatch report | Section 12 (blocker B5). |
| CI configuration (new check) | SQL construction check | Section 11 rules; must not flag safe parameterised `text()`. |

---

## 16. Verification and reconciliation checklist

Every item must show zero unexplained differences.

1. Row counts per table: SQLite copy = PostgreSQL.
2. Every source id present; no extra ids (`extra` = 0 in the staging comparison).
3. Re-running the migration: 0 inserts, 0 mismatches; a deliberately edited target row is reported and not overwritten; a changed source file is refused.
4. Every `json` value (payload, content, audit snapshots) byte-identical to the source.
5. All CHECKs and FKs pass `VALIDATE`.
6. Same-patient / same-visit: all composite FKs validate (the copy already shows 0 cross-patient mismatches in 12 tables).
7. Intakes: 27 meta ids present; 27 intake ↔ job links; 6 attached intakes with job patient = intake patient = draft patient; ready intakes paired with succeeded jobs (19 / 19, verified per pair); `check_intake_invariants()` passes for every intake.
8. Consent (**hard requirement**): all 6 attached audio intakes have a consent link; every linked event has `type = 'consent'`, the intake's patient and visit, and `granted = true`; 0 document intakes have a link. Any missing or invalid link fails the migration — no link is invented, explained away or skipped.
9. Jobs: 32 succeeded jobs pass the corrected six-section check (with `COALESCE`); 0 placeholder ids remain; the section 7 negative tests are all rejected.
10. Notes: 7 `consultation_notes` (6 `opd_v2` + 1 legacy); 4 approved, at most one per visit; `event_status` equals the event's `status`; the supersede chain read via `timeline_events` matches the source.
11. Files: every path relative (or `''`), matching the pattern and resolving inside `UPLOADS_DIR`; hashes recorded; file bytes unchanged (hash before = hash after); missing files listed.
12. Path-pattern suite (the 53 cases in section 8) passes on the test database; the backend resolver passes the same cases.
13. Users: exactly the 5 code identities; only exact name matches mapped.
14. Demo database: `/demo/reset` and purges succeed; audit UPDATE refused (section 10, T9–T11).
15. Safeguard tests of section 10 pass, each lock tested only against what it is designed to prevent: T1–T8 on a production-marked test database (privilege tests as the real `medibytes_app` login); T12 and T13 on a demo database (both now refused, since B4).
16. Full backend test suite passes on PostgreSQL 18; the F12/F13 26-case oracle matches SQLite.
17. The original SQLite file's hash and modification time are unchanged.
18. Patient data preflight (section 12, step 1): every count is 0.
19. Registration tests (section 14): blank name and blank sex give 422; valid registration succeeds; simultaneous registrations never share an MRN; seed and fixtures insert on PostgreSQL.
20. Path conversion tests (section 8) pass on Windows and on the deployment OS.
21. SQL-injection test and CI-check tests (section 11) pass.

---

## 17. Team-lead decisions (all open)

Each has a PROVISIONAL choice that keeps current behaviour; none blocks the SQLite-only preparatory phase.

| # | Decision needed | Why it matters | PROVISIONAL |
|---|---|---|---|
| D1 | Can all four roles view all patients? | Need for a care-team table and access checks. | All view; no table. |
| D2 | Can junior doctors sign? Is co-signing required? | Co-signing needs extra columns. | Only the `doctor` (Admin) role signs. |
| D3 | Can nurses register or edit patients? | Permissions; edit-tracking columns. | Unchanged. |
| D4 | May Admin sign clinical notes, or should Admin be separated? | Role values in `users`. | Keep `doctor` = Admin. |
| D5 | Is a review step required before signing? | New draft status and columns. | None. |
| D6 | Should exam / plan / diet appear in the signed OPD note? | Template and renderer change (no schema change). | Unchanged. |
| D7 | Keep extracted registration guesses? | Data retention. | Kept (`extracted_purged_at` allows later deletion). |
| D8 | Store UTC and display IST? | Column types and time-handling code. | Naive IST, as today. |
| D9 | `json` (exact bytes) or `jsonb` (normalised, indexable) for existing JSON columns? | Byte-exact behaviour vs query features. | `json`. |
| D10 | Consent event time: registration time or actual consent time? | Timeline ordering. | Registration time. |
| D11 | Which permission guards `/demo/reset`? | Unprotected today. | Admin (`doctor`), demo only. |
| D12 | How are production staff accounts created? (no users are invented) | Production `users` content. | Created by an admin process later. |
| D13 | Manual-test data goes only to a demo database? | Data separation. | Demo only. |
| D14 | When to add the evidence tables? | Search / traceability. | Later. |
| D15 | Unmatched legacy names stay as text only? | Audit attribution. | Yes. |
| D16 | Target PostgreSQL version? | `IS JSON` needs 16+. | 18. |

D8, D9 and D13 should be confirmed before the first data migration; D11 and D12 before anything reaches production.

**Not a new decision, noted for visibility:** MRN allocation uses retry-on-conflict, which keeps today's `MB-n` format and gap-free numbering, so no decision is needed. Switching to a PostgreSQL sequence instead would allow gaps and would need team-lead agreement (section 14). The change to answer whitespace-only names/sex with 422 is a correction required by the review, not a business choice.

---

## 18. Implementation blockers

| # | Blocker | Status |
|---|---|---|
| B1 | **Code prerequisites** (section 15): placeholder → NULL and job patient/visit on attachment; path helper (`rel.as_posix()`) and the `documents.py` resolver; intake state in the table; reset/purge cover new tables; demo guards (`MEDIBYTES_DEMO`, `deployment_info` startup check, route permission); `consultation_notes` writer; consent link including `consent_event_type` for every attached audio intake; failed-intake write in its own transaction. **Added by the seven-issue review:** **(A)** trim `name`/`sex` and return 422 when blank; **(B)** MRN allocation with savepoint + bounded retry on `uq_patients_mrn` conflicts; **(C)** `purge_patients_except()` deletes files only after a successful database commit; **(D)** `ensure_seed()` and `purge_legacy_cohort()` run only when `MEDIBYTES_DEMO=1`; **(E)** the SQL-construction CI check (section 11). | Open |
| B2 | **Execute the DDL on a PostgreSQL 18 test database:** all tables, CHECKs (including the corrected `ck_tj_six_sections` and its section 7 tests), FKs, triggers (including the consent invariant tests in 6.1 and the production deletion trigger 6.6), deferred constraints, `IS JSON`, the `event_status` cascade, reset/purge, privileges, and the safeguard tests T1–T12 (privilege tests as the real `medibytes_app` login; T13 belongs to B4). (Only the path patterns have been executed so far.) | Open |
| B3 | **Tests on PostgreSQL:** full backend suite, the F12/F13 oracle, the registration tests (section 14) and the SQL-injection tests (section 11). | Open |
| B4 | **Before production only:** real staff accounts **[D12]** and the login phase. Done on `feat/admin-tabs` (database plan Phase 2): password sign-in (Argon2id), signed session cookie, server-side sessions (`user_sessions`, migration 0009: revoked on logout, password change and deactivation), `X-User-Id` only in the automated tests, CSRF header, sign-in throttling, system link needs its secret on every system route, start-up refuses unsafe settings; T12 and T13 pass. Still open: step-up at signing, and the first passwords for real staff (`python -m app.set_password`). | Partly done |
| B5 | **Migration tooling:** data preflight → stage → compare → insert-new-only, with run ledger and mismatch report; fails on any missing consent link (section 12). | Designed; to be built |

---

## 19. Design approval vs implementation readiness

- **Design approval:** this document is ready for team-lead review. Approval means agreeing the structure above and answering (or accepting the PROVISIONAL choices for) D1–D16. Nothing in it has been implemented, and apart from the path patterns and the in-memory path-conversion check, none of its SQL or tests have been run.
- **Implementation readiness:** **NOT READY FOR IMPLEMENTATION** until the team lead approves the design and the open decisions, and blockers B1–B5 are cleared. After design approval, only the preparatory phase may begin — an Alembic baseline that changes nothing, plus the B1 code prerequisites, all on fresh or copied SQLite databases with the existing tests (section 14, "SQLite preparatory phase"). PostgreSQL work (B2, B3, B5) follows on a separate test database using a **copy** of the SQLite file. Production additionally requires B4.

---

## Appendix — corrections incorporated

### A. From the final focused review (six issues)

| # | Issue | Outcome in this document |
|---|---|---|
| 1 | System role | Confirmed `integration` (matches `SYSTEM_ROLE` in code). `'system'` remains only an `actor_type` / `author_type` value. No change. |
| 2 | Consent event type | Added `intake_captures.consent_event_type` + `ck_intake_consent_type` + `ck_intake_consent_type_pair`; added `uq_evt_typed`; `fk_intake_consent` is now 4-column, so the link must be a `consent` event of the same patient and visit. |
| 3 | Intake/job existence | Replaced the earlier attachment trigger with `check_intake_invariants()` and two deferred constraint triggers: document intakes never have jobs; failed audio intakes may lack one; other audio intakes need exactly one; ready ⇒ succeeded; attached ⇒ same patient/visit; linked consent ⇒ granted. Code note: failed-intake write in its own transaction. |
| 4 | Supersede duplication | Removed `consultation_notes.supersedes_event_id`, `uq_notes_supersedes` and `fk_note_supersedes`; the chain is stored only in `timeline_events.supersedes_event_id`. |
| 5 | Path regex | Patterns unchanged; executed on PostgreSQL 18.7 with 53 cases, all as intended. Optional: strip leading dots in the backend cleaner. |
| 6 | Migration retry safety | Replaced "re-run with `ON CONFLICT DO NOTHING`" with stage → compare (`row_to_json(...)::text`) → insert new only, run ledger, mismatch report, non-zero exit; never overwrite. |

### B. From the independent review of the final document (seven issues)

| # | Issue | Finding | Outcome in this document |
|---|---|---|---|
| 1 | Six-section CHECK | Real defect: a missing key made the CHECK evaluate to NULL, which passes. | `ck_tj_six_sections` wrapped in `COALESCE(…, false)` (section 3); explanation and 16 test cases (section 7); checklist item 9. |
| 2 | Windows path conversion | Not a defect: the earlier expression works on Python 3.11.9 / win32 (executed in memory). | Clarified to `rel.as_posix()`, with an explicit ban on converting through `str()`; path-conversion tests (section 8); checklist item 20. |
| 3 | Consent invariant | Real gap: an attached audio intake could have no consent link. | `ck_intake_document_no_consent`; `check_intake_invariants()` requires a granted consent event of the same patient and visit for every attached audio intake, checked at commit; `ct_consent_event_invariants` re-checks when a linked event changes; tests (6.1); section 9; migration fails on a missing link (sections 12, 13; checklist item 8). |
| 4 | Production safeguards | Overstated: the locks protect different operations; files could be lost before a refused commit; demo seeding was stopped only by the application guard; `X-User-Id` is spoofable. | Section 10 rewritten with a per-lock table and tests T1–T13; new production deletion trigger for all application tables (6.6); production login has no DELETE/TRUNCATE on any of the 25 tables and is neither owner nor superuser (section 11); responsibilities split into database, application, filesystem and authentication layers; B1-C, B1-D. |
| 5 | Table count | Wording error. | Section 1: 4 new + 7 changed + 1 type-mapping only (`llm_calls`) + 13 type-mapping only = 25; 21 existing tables match the models. |
| 6 | SQL-injection wording | Too broad: banned safe parameterised `text()`, which the code already uses correctly. | Section 11 rewritten as seven rules plus tests; CI check must not flag `seed.py:730/744`; B1-E. |
| 7 | Required patient fields | NOT NULL is safe; the new blank-value CHECKs would turn accepted requests into 500s; MRN allocation is not concurrency-safe. | Section 14: B1-A (trim + 422), B1-B (savepoint + bounded retry), registration tests; section 12: data preflight; checklist items 18–19. |

**Follow-up from the independent full-document check of this revision.** Two problems found and fixed:
- **SQLite preparatory phase:** it now states which SQLite databases B1 runs on, how the demo marker works there, and that development, test and CI setups must set `MEDIBYTES_DEMO=1`. These are listed as deliberate behaviour changes in section 14.
- **Test T1:** now uses `TRUNCATE … CASCADE`. A plain `TRUNCATE` hits PostgreSQL's foreign-key check before the trigger runs, so it would not test the trigger.

Minor fixes:
- write order inside `_attach_intake()` (section 15);
- check-evaluation order for invalid JSON (section 7);
- lock 1 and lock 3 wording, plus TEMP/CREATE privileges (sections 10, 11);
- T13 moved under B4;
- migration step 3 table count;
- the test-module count, now 45;
- a verification row for the read-only data counts.

**Second full read-through of this revision.** No blocking problems. Five wording fixes:
- section 7's invalid-JSON bullet now matches its test table;
- the injection test also uses `'; DROP TABLE patients;--`;
- lock 1 now says triggers fire for every login and only an owner or superuser can bypass them;
- T6 now checks for "no demo data" rather than "no rows";
- the MRN text now says the different-MRN guarantee applies on PostgreSQL, with SQLite behaviour unchanged until cutover.
