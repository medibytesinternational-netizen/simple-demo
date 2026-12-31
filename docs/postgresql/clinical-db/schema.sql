-- MediBytes clinical database: core, notes, structured facts, concepts, findings.
-- Approved design schema (see ../MediBytes-Clinical-Database-Design.md, decisions C1–C13).
-- Target: PostgreSQL 18. Run on an empty database: psql -v ON_ERROR_STOP=1 -f schema.sql
--
-- Conventions
--   * Every tenant-owned table has tenant_id, a primary key that starts with tenant_id, and
--     foreign keys that include tenant_id, so a row can never point at another hospital's row and
--     the tables can later be hash-partitioned on tenant_id without changing any key.
--   * Existing text ids (pat_..., enc_..., evt_...) are kept as varchar(64).
--   * Times are timestamptz. Each tenant's display time zone is in tenants.timezone.
--   * Row-level security on tenant_id is enabled and forced on every tenant table (bottom of file).
--   * Foreign keys between tenant tables are DEFERRABLE INITIALLY DEFERRED (as in 434116c): the demo
--     reset (seed._clear) deletes tables in an order immediate checks reject; checks run at commit.

BEGIN;

-- ─────────────────────────────────────────────────────────────── helpers
-- One normalisation key for drug, substance, lab and condition names. Replaces the two different
-- Python versions (services/medicines.py _norm and services/leakage.py _norm).
CREATE FUNCTION norm_key(t text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
RETURN lower(regexp_replace(regexp_replace(btrim(t), '[[:space:]]+', ' ', 'g'), '[.;,:]+$', ''));

-- ─────────────────────────────────────────────────────────────── tenancy and identity
CREATE TABLE tenants (
  id          varchar(32) PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9_]*$'),
  name        text        NOT NULL CHECK (btrim(name) <> ''),
  timezone    text        NOT NULL DEFAULT 'Asia/Kolkata',
  environment varchar(12) NOT NULL CHECK (environment IN ('demo', 'production')),
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
  tenant_id     varchar(32) NOT NULL REFERENCES tenants (id),
  id            varchar(64) NOT NULL,
  display_name  text        NOT NULL CHECK (btrim(display_name) <> ''),
  role          varchar(32) NOT NULL CHECK (role IN ('doctor', 'senior_doctor', 'junior_doctor', 'nurse', 'integration')),
  is_person     boolean     NOT NULL DEFAULT true,
  email         varchar(254),
  password_hash text,
  is_active     boolean     NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  CHECK ((role = 'integration') = (NOT is_person)),
  CHECK (is_person OR password_hash IS NULL)
);
CREATE UNIQUE INDEX uq_users_email ON users (tenant_id, lower(email)) WHERE email IS NOT NULL;

-- ─────────────────────────────────────────────────────────────── patients and visits
-- Allergy and problem facts are authoritative from M1. The JSON snapshots stay through M2 so
-- the existing readers remain available during comparison; M3 removes them.
CREATE TABLE patients (
  tenant_id          varchar(32) NOT NULL REFERENCES tenants (id),
  id                 varchar(64) NOT NULL,
  mrn                varchar(32) NOT NULL,
  name               text        NOT NULL CHECK (btrim(name) <> ''),
  age                integer     NOT NULL CHECK (age BETWEEN 0 AND 130),
  sex                text        NOT NULL CHECK (btrim(sex) <> ''),
  -- Compatibility snapshots retained through M2; typed facts become authoritative in M1.
  allergies          jsonb       NOT NULL DEFAULT '[]',
  problems           jsonb       NOT NULL DEFAULT '[]',
  weight_kg          numeric(5, 1) CHECK (weight_kg > 0),
  height_cm          numeric(5, 1) CHECK (height_cm > 0),
  code_status        text        NOT NULL DEFAULT 'Full code',
  created_by_user_id varchar(64),
  created_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, mrn),
  FOREIGN KEY (tenant_id, created_by_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_patients_name ON patients (tenant_id, lower(name), age);

CREATE TABLE encounters (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  kind              varchar(8)  NOT NULL CHECK (kind IN ('OPD', 'IPD', 'ICU', 'DAYCARE', 'ER')),
  ward              text,
  bed               text,
  attending_name    text,
  attending         text,        -- SQLite ORM compatibility through M2
  attending_user_id varchar(64),
  admitted_at       timestamptz,
  discharged_at     timestamptz,
  status            varchar(12) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'closed', 'discharged')),
  created_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, attending_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (discharged_at IS NULL OR admitted_at IS NULL OR discharged_at >= admitted_at)
);
CREATE INDEX ix_enc_patient ON encounters (tenant_id, patient_id, admitted_at DESC);

CREATE TABLE documents (
  tenant_id       varchar(32) NOT NULL,
  id              varchar(64) NOT NULL,
  patient_id      varchar(64) NOT NULL,
  encounter_id    varchar(64),
  doc_type        text        NOT NULL,
  filename        text,
  mime            text,
  path            text CHECK (path IS NULL OR path = '' OR (path ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*$' AND path !~ '(^|/)\.+(/|$)')),
  file_sha256     char(64) CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  file_size_bytes bigint CHECK (file_size_bytes >= 0),
  image_kind      varchar(10) NOT NULL DEFAULT 'file' CHECK (image_kind IN ('file', 'generated', 'svg')),
  ocr_status      varchar(20) NOT NULL DEFAULT 'pending'
                  CHECK (ocr_status IN ('pending', 'needs_confirmation', 'needs_manual_entry', 'confirmed', 'reviewed')),
  raw_text        text,
  extracted       jsonb       NOT NULL DEFAULT '{}',   -- F8 fields read from the scan, before a person confirms them
  uploaded_by     text,
  uploaded_at     timestamptz NOT NULL DEFAULT now(),
  confirmed_by    text,
  confirmed_at    timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);

-- ─────────────────────────────────────────────────────────────── the record
-- The clinical record and the source of truth. Facts below are derived from it and rebuildable.
CREATE TABLE timeline_events (
  tenant_id           varchar(32) NOT NULL,
  id                  varchar(64) NOT NULL,
  patient_id          varchar(64) NOT NULL,
  encounter_id        varchar(64),
  type                text        NOT NULL,
  subtype             text,
  title               text        NOT NULL,
  body_text           text,
  payload             jsonb       NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
  source              text        NOT NULL,
  author_type         text        NOT NULL CHECK (author_type IN ('human', 'model', 'system', 'device', 'integration')),
  author_name         text        NOT NULL,
  author_user_id      varchar(64),
  status              varchar(12) NOT NULL DEFAULT 'approved' CHECK (status IN ('approved', 'superseded')),
  confidence          real CHECK (confidence BETWEEN 0 AND 1),
  supersedes_event_id varchar(64),
  document_id         varchar(64),
  occurred_at         timestamptz NOT NULL,
  created_at          timestamptz NOT NULL DEFAULT now(),
  created_xact        xid8        NOT NULL DEFAULT pg_current_xact_id(),   -- set by trigger; see write-once below
  approved_by_name    text,
  approved_by         text,       -- SQLite ORM compatibility through M2
  approved_by_user_id varchar(64),
  approved_at         timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  UNIQUE (tenant_id, id, patient_id, status),                   -- target for notes (status follows by cascade)
  UNIQUE (tenant_id, supersedes_event_id),                      -- an event is replaced at most once
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, supersedes_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, document_id, patient_id) REFERENCES documents (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, author_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, approved_by_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_evt_visit_type ON timeline_events (tenant_id, patient_id, encounter_id, type, status, occurred_at DESC);
CREATE INDEX ix_evt_patient_time ON timeline_events (tenant_id, patient_id, occurred_at DESC);

-- An event is written once. Its content may change only inside the transaction that created it
-- (approval hooks fill in payload keys before commit); afterwards the only allowed change is
-- approved -> superseded. Later changes, such as a lab being reviewed, are new events.
-- created_xact holds the top-level transaction id (also correct for rows inserted in a savepoint,
-- where xmin would be a sub-transaction id); the insert trigger stops the application forging it.
CREATE FUNCTION timeline_events_stamp_xact() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.created_xact := pg_current_xact_id();
  RETURN NEW;
END $$;
CREATE TRIGGER trg_events_stamp_xact BEFORE INSERT ON timeline_events
  FOR EACH ROW EXECUTE FUNCTION timeline_events_stamp_xact();

CREATE FUNCTION timeline_events_write_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.created_xact = pg_current_xact_id() AND NEW.created_xact = OLD.created_xact THEN
    RETURN NEW;                                         -- same transaction that inserted the row
  END IF;
  IF OLD.status = 'approved' AND NEW.status = 'superseded'
     AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'timeline event % is write-once: record a new event instead', OLD.id
    USING ERRCODE = 'integrity_constraint_violation';
END $$;
CREATE TRIGGER trg_events_write_once BEFORE UPDATE ON timeline_events
  FOR EACH ROW EXECUTE FUNCTION timeline_events_write_once();

CREATE TABLE drafts (
  tenant_id          varchar(32) NOT NULL,
  id                 varchar(64) NOT NULL,
  feature            varchar(16) NOT NULL,
  patient_id         varchar(64) NOT NULL,
  encounter_id       varchar(64) NOT NULL,
  status             varchar(16) NOT NULL DEFAULT 'draft_ready' CHECK (status IN ('draft_ready', 'human_edited', 'approved', 'rejected')),
  content            jsonb       NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(content) = 'object'),
  schema_version     text        NOT NULL,
  prompt_version     text        NOT NULL,
  model              text,
  llm_call_id        varchar(64),
  evidence_event_ids     varchar(64)[] NOT NULL DEFAULT '{}',
  created_from_event_ids varchar(64)[] NOT NULL DEFAULT '{}',
  edited_by          text,
  approved_by        text,
  committed_event_id varchar(64),
  idempotency_key    text,
  rejected_reason    text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  UNIQUE (tenant_id, committed_event_id),
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, committed_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (status <> 'approved' OR committed_event_id IS NOT NULL),
  CHECK (status <> 'rejected' OR rejected_reason IS NOT NULL)
);
CREATE UNIQUE INDEX uq_drafts_idem ON drafts (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX ix_drafts_visit ON drafts (tenant_id, patient_id, encounter_id, feature, status);

-- ─────────────────────────────────────────────────────────────── notes and claims
-- One row per signed note of any type (consult, admission, round, progress, nursing, referral,
-- discharge ...). It is the note's event, seen as a note: status mirrors the event by cascade.
CREATE TABLE notes (
  tenant_id         varchar(32) NOT NULL,
  event_id          varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),               -- may be NULL: add_event() accepts encounter_id=None
  event_status      varchar(12) NOT NULL,
  note_type         text        NOT NULL,      -- consult_note, admission_note, round_note, discharge_summary ...
  feature           varchar(8),                -- F1 ... F11
  format            varchar(16) NOT NULL,      -- opd_v2, admit_v2, progress_v2, legacy ...
  author_role       varchar(32),
  signed_by_name    text        NOT NULL,
  signed_by_user_id varchar(64),
  signed_at         timestamptz NOT NULL,
  draft_id          varchar(64),
  document_id       varchar(64),
  PRIMARY KEY (tenant_id, event_id),
  UNIQUE (tenant_id, event_id, patient_id),
  UNIQUE (tenant_id, draft_id),
  FOREIGN KEY (tenant_id, event_id, patient_id, event_status)
    REFERENCES timeline_events (tenant_id, id, patient_id, status) ON UPDATE CASCADE ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, document_id, patient_id) REFERENCES documents (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, signed_by_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_notes_visit ON notes (tenant_id, patient_id, encounter_id, note_type, signed_at DESC);

-- One row per claim: the unit every note is made of today ({text, source_event_ids,
-- source_segment_ids, confidence, human_authored, origin}). Searchable by full text.
CREATE TABLE note_claims (
  tenant_id          varchar(32) NOT NULL,
  id                 varchar(64) NOT NULL,
  note_event_id      varchar(64) NOT NULL,
  patient_id         varchar(64) NOT NULL,
  section            text        NOT NULL,     -- schema key: chief_complaints, assessment, plan, note_claims ...
  ordinal            smallint    NOT NULL CHECK (ordinal >= 0),
  text               text        NOT NULL CHECK (btrim(text) <> ''),
  origin             text,                     -- recording, opd, record, clinician ...
  human_authored     boolean     NOT NULL DEFAULT false,
  confidence         real CHECK (confidence BETWEEN 0 AND 1),
  source_event_ids   varchar(64)[] NOT NULL DEFAULT '{}',
  source_segment_ids text[]      NOT NULL DEFAULT '{}',
  search             tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  UNIQUE (tenant_id, note_event_id, section, ordinal),
  FOREIGN KEY (tenant_id, note_event_id, patient_id) REFERENCES notes (tenant_id, event_id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_claims_search ON note_claims USING gin (search);
CREATE INDEX ix_claims_patient ON note_claims (tenant_id, patient_id, section);

-- ─────────────────────────────────────────────────────────────── concept dictionary
-- Shared reference data (no tenant_id, no RLS): one id per drug, class, substance, lab ...
-- Codes (SNOMED CT, RxNorm, LOINC) are optional and can be filled in later.
CREATE TABLE concepts (
  id          varchar(64) PRIMARY KEY,
  kind        varchar(16) NOT NULL CHECK (kind IN ('drug', 'drug_class', 'substance', 'lab', 'vital', 'procedure', 'study', 'condition', 'specialty')),
  display     text        NOT NULL,
  norm_key    text        NOT NULL,
  code_system text,
  code        text,
  UNIQUE (kind, norm_key),
  CHECK (norm_key = norm_key(display)),
  CHECK ((code_system IS NULL) = (code IS NULL))
);

-- Other spellings that mean the same concept ("PCN", "penicillins", "Amoxycillin").
CREATE TABLE concept_aliases (
  norm_key   text        NOT NULL,
  kind       varchar(16) NOT NULL,
  concept_id varchar(64) NOT NULL REFERENCES concepts (id),
  PRIMARY KEY (kind, norm_key)
);

-- member_of: drug -> class (flucloxacillin member_of penicillins).
-- interacts_with: drug <-> drug, stored once per direction.
-- renal_limit: drug -> lab, detail {"below": 30} (metformin with eGFR).
CREATE TABLE concept_relations (
  concept_id        varchar(64) NOT NULL REFERENCES concepts (id),
  relation          varchar(16) NOT NULL CHECK (relation IN ('member_of', 'interacts_with', 'renal_limit')),
  target_concept_id varchar(64) NOT NULL REFERENCES concepts (id),
  detail            jsonb       NOT NULL DEFAULT '{}',
  PRIMARY KEY (concept_id, relation, target_concept_id),
  CHECK (concept_id <> target_concept_id)
);

-- ─────────────────────────────────────────────────────────────── structured facts
-- Every fact table shares the same leading columns:
--   source_event_id  the event the fact was read from (deleting the event deletes the fact)
--   source_claim_id  the claim, when the fact was extracted from claim text
--   assertion        affirmed | negated  ("no known allergies", "do not give X" are negated facts)
--   provenance       structured (typed payload field) | extracted (from claim text) | manual
--   verification     unverified | verified | refuted; contradiction rules trust structured or verified facts
--   projector_version  which projector wrote it; a new version rebuilds the facts
--   effective_at     when the fact became true clinically (ordered at, observed at, recorded at)
-- A fact is current when its source event is approved (see the current_* views).

CREATE TABLE allergy_facts (
  tenant_id            varchar(32) NOT NULL,
  id                   varchar(64) NOT NULL,
  patient_id           varchar(64) NOT NULL,
  encounter_id         varchar(64),
  source_event_id      varchar(64) NOT NULL,
  source_claim_id      varchar(64),
  assertion            varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance           varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification         varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version    smallint    NOT NULL,
  effective_at         timestamptz NOT NULL,
  recorded_at          timestamptz NOT NULL DEFAULT now(),
  substance_concept_id varchar(64) REFERENCES concepts (id),
  substance_text       text,                    -- NULL with assertion = negated means "no known allergies"
  reaction             text,
  criticality          varchar(8) CHECK (criticality IN ('low', 'high', 'unknown')),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL),
  CHECK (assertion = 'negated' OR substance_text IS NOT NULL)
);
CREATE INDEX ix_allergy_patient ON allergy_facts (tenant_id, patient_id, substance_concept_id);
CREATE INDEX ix_allergy_source ON allergy_facts (tenant_id, source_event_id);

-- Orders, administrations, reconciliation decisions and plan actions for medicines.
CREATE TABLE medication_facts (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  source_event_id   varchar(64) NOT NULL,
  source_claim_id   varchar(64),
  assertion         varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance        varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification      varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version smallint    NOT NULL,
  effective_at      timestamptz NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  fact_kind         varchar(14) NOT NULL CHECK (fact_kind IN ('order', 'administration', 'decision', 'plan_action')),
  drug_concept_id   varchar(64) REFERENCES concepts (id),
  drug_text         text        NOT NULL,
  drug_key          text        GENERATED ALWAYS AS (norm_key(drug_text)) STORED,
  dose              text,
  route             text,
  frequency         text,
  indication        text,
  context           varchar(10) CHECK (context IN ('home', 'inpatient', 'discharge')),
  action            varchar(10) CHECK (action IN ('start', 'continue', 'change', 'hold', 'stop')),
  status            varchar(10) NOT NULL,
  due_at            timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL),
  -- One status vocabulary per kind; legacy spellings are mapped by the projector (held -> on_hold, discontinued -> stopped).
  CHECK (CASE fact_kind
           WHEN 'order'          THEN status IN ('active', 'on_hold', 'stopped') AND context IS NOT NULL
           WHEN 'administration' THEN status IN ('given', 'held', 'refused')
           WHEN 'decision'       THEN status = 'decided' AND action IS NOT NULL
           WHEN 'plan_action'    THEN status IN ('open', 'done', 'cancelled') AND action IS NOT NULL
         END)
);
CREATE INDEX ix_med_visit_drug ON medication_facts (tenant_id, patient_id, encounter_id, fact_kind, drug_key, effective_at DESC);
CREATE INDEX ix_med_source ON medication_facts (tenant_id, source_event_id);

CREATE TABLE condition_facts (
  tenant_id            varchar(32) NOT NULL,
  id                   varchar(64) NOT NULL,
  patient_id           varchar(64) NOT NULL,
  encounter_id         varchar(64),
  source_event_id      varchar(64) NOT NULL,
  source_claim_id      varchar(64),
  assertion            varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance           varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification         varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version    smallint    NOT NULL,
  effective_at         timestamptz NOT NULL,
  recorded_at          timestamptz NOT NULL DEFAULT now(),
  condition_concept_id varchar(64) REFERENCES concepts (id),
  condition_text       text        NOT NULL,
  role                 varchar(16) NOT NULL CHECK (role IN ('chief_complaint', 'provisional', 'admission', 'past', 'discharge', 'problem_list')),
  clinical_status      varchar(10) NOT NULL DEFAULT 'active' CHECK (clinical_status IN ('active', 'resolved')),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL)
);
CREATE INDEX ix_condition_visit ON condition_facts (tenant_id, patient_id, encounter_id, role);

-- Vitals, laboratory results and device readings. The highest-volume table: its key includes
-- effective_at so it can be range-partitioned by month later without changing the key.
CREATE TABLE observation_facts (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  source_event_id   varchar(64) NOT NULL,
  source_claim_id   varchar(64),
  assertion         varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance        varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification      varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version smallint    NOT NULL,
  effective_at      timestamptz NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  category          varchar(14) NOT NULL CHECK (category IN ('vital', 'lab', 'ventilator', 'infusion', 'intake_output', 'neuro', 'lines', 'skin', 'medication', 'other')),
  code_concept_id   varchar(64) REFERENCES concepts (id),
  label             text        NOT NULL,
  label_key         text        GENERATED ALWAYS AS (norm_key(label)) STORED,
  value_num         numeric,
  value_text        text,
  unit              text,
  ref_low           numeric,
  ref_high          numeric,
  ref_text          text,
  flag              varchar(10) NOT NULL DEFAULT 'unknown' CHECK (flag IN ('normal', 'high', 'low', 'critical', 'abnormal', 'unknown')),
  review_status     varchar(14) NOT NULL DEFAULT 'not_applicable' CHECK (review_status IN ('unreviewed', 'reviewed', 'not_applicable')),
  device            text,
  PRIMARY KEY (tenant_id, id, effective_at),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL),
  CHECK (value_num IS NOT NULL OR value_text IS NOT NULL)
);
CREATE INDEX ix_obs_visit_label ON observation_facts (tenant_id, patient_id, encounter_id, category, label_key, effective_at DESC);
CREATE INDEX ix_obs_unreviewed ON observation_facts (tenant_id, patient_id) WHERE review_status = 'unreviewed';

CREATE TABLE procedure_facts (
  tenant_id            varchar(32) NOT NULL,
  id                   varchar(64) NOT NULL,
  patient_id           varchar(64) NOT NULL,
  encounter_id         varchar(64),
  source_event_id      varchar(64) NOT NULL,
  source_claim_id      varchar(64),
  assertion            varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance           varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification         varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version    smallint    NOT NULL,
  effective_at         timestamptz NOT NULL,
  recorded_at          timestamptz NOT NULL DEFAULT now(),
  procedure_concept_id varchar(64) REFERENCES concepts (id),
  procedure_text       text        NOT NULL,
  billing_code         text,
  performed_by         text,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL)
);
CREATE INDEX ix_procedure_visit ON procedure_facts (tenant_id, patient_id, encounter_id);

-- Investigation requests, referrals and record requests, as the note or event that ordered them said.
-- Whether one is still open is the workflow table's status (investigation_requests, referrals,
-- document_requests); see open_requests in queries.sql.
CREATE TABLE order_facts (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  source_event_id   varchar(64) NOT NULL,
  source_claim_id   varchar(64),
  assertion         varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance        varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification      varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version smallint    NOT NULL,
  effective_at      timestamptz NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  order_kind        varchar(14) NOT NULL CHECK (order_kind IN ('investigation', 'referral', 'record_request')),
  target_concept_id varchar(64) REFERENCES concepts (id),
  target_text       text        NOT NULL,       -- study, specialty or record asked for
  priority          varchar(10) CHECK (priority IN ('routine', 'urgent', 'stat', 'immediate')),
  status            varchar(10) NOT NULL CHECK (status IN ('requested', 'sent', 'resulted', 'cancelled', 'overdue')),
  request_ref       varchar(64),                -- investigation_requests / referrals / document_requests id
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL)
);
CREATE INDEX ix_order_visit ON order_facts (tenant_id, patient_id, encounter_id, order_kind);

-- Diet, follow-up, general advice, red flags and nursing instructions.
CREATE TABLE instruction_facts (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  source_event_id   varchar(64) NOT NULL,
  source_claim_id   varchar(64),
  assertion         varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance        varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification      varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version smallint    NOT NULL,
  effective_at      timestamptz NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  kind              varchar(10) NOT NULL CHECK (kind IN ('diet', 'follow_up', 'general', 'red_flag', 'nursing')),
  text              text        NOT NULL CHECK (btrim(text) <> ''),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL)
);
CREATE INDEX ix_instruction_visit ON instruction_facts (tenant_id, patient_id, encounter_id, kind);

-- Consent: recording the consultation, and any other consent a feature asks for. A negated
-- assertion is a refusal. Audio capture checks the latest one (see current_consents).
CREATE TABLE consent_facts (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  source_event_id   varchar(64) NOT NULL,
  source_claim_id   varchar(64),
  assertion         varchar(8)  NOT NULL DEFAULT 'affirmed' CHECK (assertion IN ('affirmed', 'negated')),
  provenance        varchar(10) NOT NULL CHECK (provenance IN ('structured', 'extracted', 'manual')),
  verification      varchar(10) NOT NULL DEFAULT 'unverified' CHECK (verification IN ('unverified', 'verified', 'refuted')),
  projector_version smallint    NOT NULL,
  effective_at      timestamptz NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  consent_type      text        NOT NULL,       -- consultation_capture, ...
  captured_by       text,
  note              text,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_claim_id, patient_id) REFERENCES note_claims (tenant_id, id, patient_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (provenance <> 'extracted' OR source_claim_id IS NOT NULL)
);
CREATE INDEX ix_consent_patient ON consent_facts (tenant_id, patient_id, consent_type, effective_at DESC);

-- ─────────────────────────────────────────────────────────────── current state
-- The one definition of "current": the source event is approved (not superseded), and for
-- facts that replace each other, the newest fact for the same key wins.

-- One row per patient, assertion and substance. The same allergy is often recorded more than once
-- (registration, the allergy record, the F2 verification); the verified, then newest, one stands
-- for all, so a rule fires once per allergy, not once per mention.
CREATE VIEW current_allergies WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.assertion, coalesce(f.substance_concept_id, norm_key(f.substance_text))) f.*
FROM allergy_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved' AND f.verification <> 'refuted'
ORDER BY f.tenant_id, f.patient_id, f.assertion, coalesce(f.substance_concept_id, norm_key(f.substance_text)),
         f.verification = 'verified' DESC, f.effective_at DESC, f.id DESC;

CREATE VIEW current_consents WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.consent_type) f.*
FROM consent_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved'
ORDER BY f.tenant_id, f.patient_id, f.consent_type, f.effective_at DESC, f.id DESC;

-- Latest order per visit, context and drug; a stopped drug stays visible with status 'stopped'.
CREATE VIEW current_medication_orders WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.encounter_id, f.context, f.drug_key) f.*
FROM medication_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved' AND f.fact_kind = 'order' AND f.assertion = 'affirmed'
ORDER BY f.tenant_id, f.patient_id, f.encounter_id, f.context, f.drug_key, f.effective_at DESC, f.id DESC;

CREATE VIEW open_medication_plan_actions WITH (security_invoker = true) AS
SELECT f.* FROM medication_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved' AND f.fact_kind = 'plan_action' AND f.status = 'open';

CREATE VIEW latest_observations WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.encounter_id, f.category, f.label_key) f.*
FROM observation_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved'
ORDER BY f.tenant_id, f.patient_id, f.encounter_id, f.category, f.label_key, f.effective_at DESC, f.id DESC;

-- ─────────────────────────────────────────────────────────────── contradictions and findings
CREATE TABLE contradiction_rules (
  code        varchar(32) PRIMARY KEY,
  version     smallint    NOT NULL,
  severity    varchar(8)  NOT NULL CHECK (severity IN ('critical', 'warning', 'info')),
  description text        NOT NULL,
  replaces    text                      -- the code path it replaces today
);

-- One row per detected problem. fact_a / fact_b point at the two facts that disagree (or one fact
-- for single-fact rules). dedupe_key is the rule plus its sorted evidence event ids (stable across rebuilds);
-- the fingerprint changes when the facts change, which reopens the finding.
CREATE TABLE findings (
  tenant_id         varchar(32) NOT NULL,
  id                varchar(64) NOT NULL,
  patient_id        varchar(64) NOT NULL,
  encounter_id      varchar(64),
  rule_code         varchar(32) NOT NULL REFERENCES contradiction_rules (code),
  fact_a_table      varchar(24) NOT NULL,
  fact_a_id         varchar(64) NOT NULL,
  fact_b_table      varchar(24),
  fact_b_id         varchar(64),
  evidence_event_ids varchar(64)[] NOT NULL CHECK (cardinality(evidence_event_ids) >= 1),
  dedupe_key        text        NOT NULL,
  fingerprint       char(40)    NOT NULL,
  status            varchar(10) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
  resolution_note   text,
  first_seen_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at      timestamptz NOT NULL DEFAULT now(),
  resolved_at       timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, dedupe_key),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK ((fact_b_table IS NULL) = (fact_b_id IS NULL)),
  CHECK (status = 'open' OR resolved_at IS NOT NULL),
  CHECK (status <> 'dismissed' OR resolution_note IS NOT NULL)
);
CREATE INDEX ix_findings_open ON findings (tenant_id, patient_id, status, rule_code);

INSERT INTO contradiction_rules (code, version, severity, description, replaces) VALUES
  ('allergy_vs_nka',        1, 'critical', 'A recorded allergy and a "no known allergies" statement for the same patient', 'claims.py allergy contradiction; rules.py R5'),
  ('allergy_vs_order',      1, 'critical', 'An active order for a drug that is, or belongs to the class of, a recorded allergy', 'rules.py R2 (penicillin only)'),
  ('hold_vs_active_order',  1, 'warning',  'An open plan to hold or stop a drug while its order is still active', 'claims.py plan/text hold contradiction; rules.py R6 (metformin only)'),
  ('interaction',           1, 'critical', 'Two active orders whose drugs interact', 'rules.py R4'),
  ('renal_limit',           1, 'critical', 'An active order for a drug whose renal limit is crossed by the latest result', 'rules.py R1 (metformin only)'),
  ('unreviewed_abnormal',   1, 'warning',  'The latest result is abnormal and nobody has reviewed it', 'rules.py R3');

-- ═══════════════════════════════════════════════════════════════ workflow, billing and platform
-- The tables behind the operational features. Same conventions as above. Status lists are the
-- values the code writes today (grep of the services and routes, checked against every row the
-- backend test suite writes; see tools/capture_plugin.py).

-- F15 ward-round tasks. Allowed moves are services/tasks.py TRANSITIONS; the table only holds states.
CREATE TABLE tasks (
  tenant_id              varchar(32) NOT NULL,
  id                     varchar(64) NOT NULL,
  patient_id             varchar(64) NOT NULL,
  encounter_id           varchar(64),
  title                  text        NOT NULL CHECK (btrim(title) <> ''),
  detail                 text,
  status                 varchar(12) NOT NULL DEFAULT 'proposed'
                         CHECK (status IN ('proposed', 'accepted', 'acknowledged', 'in_progress', 'completed', 'cancelled')),
  priority               varchar(10) NOT NULL DEFAULT 'routine',
  category               text        NOT NULL DEFAULT 'general',
  assignee_role          varchar(16) CHECK (assignee_role IN ('senior_doctor', 'junior_doctor', 'nurse')),
  owner                  text,
  assigned_to            text,
  assigned_by            text,
  assigned_at            timestamptz,
  acknowledged_by        text,
  acknowledged_at        timestamptz,
  due_at                 timestamptz,
  queue_rank             integer     NOT NULL DEFAULT 0,
  escalation_level       smallint    NOT NULL DEFAULT 0 CHECK (escalation_level >= 0),
  escalated_at           timestamptz,
  escalation_reason      text,
  source_event_id        varchar(64),       -- the note that proposed it
  accepted_from_draft_id varchar(64),
  completion_event_id    varchar(64),       -- the task_completed event
  assigned_user_id       varchar(64),       -- AZ-10: a registered staff member (migration 0023); null for an external name
  completed_at           timestamptz,
  created_by             text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, completion_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, accepted_from_draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, assigned_user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
  -- No "completed needs completed_at" rule: the seeded completed task has none, and the code does not promise it.
);
CREATE INDEX ix_tasks_queue ON tasks (tenant_id, assignee_role, status, queue_rank);
CREATE INDEX ix_tasks_patient ON tasks (tenant_id, patient_id, encounter_id, status);

-- F5 alerts (rules.py). Kept until decision C1, which may fold them into findings.
CREATE TABLE alerts (
  tenant_id          varchar(32) NOT NULL,
  id                 varchar(64) NOT NULL,
  patient_id         varchar(64) NOT NULL,
  encounter_id       varchar(64),
  rule_id            varchar(32) NOT NULL,
  dedupe_key         text        NOT NULL,
  severity           varchar(10) NOT NULL DEFAULT 'warning',
  status             varchar(12) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved', 'dismissed')),
  title              text        NOT NULL,
  explanation        text,
  recommended_action text,
  evidence_event_ids varchar(64)[] NOT NULL DEFAULT '{}',
  acknowledged_by    text,
  dismissed_by       text,
  dismissal_reason   text,
  dismissal_category text,
  resolution         text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  resolved_at        timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, dedupe_key),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_alerts_open ON alerts (tenant_id, patient_id, status);

-- F10 investigation requests, F11 referrals, record requests: the live workflow state.
-- These tables are the authority for "is it still open". order_facts keep what was ordered, from
-- the events; discharge_pending (queries.sql) reads the status from here, because exporting a
-- request or matching a record changes this row and writes no event.
CREATE TABLE investigation_requests (
  tenant_id           varchar(32) NOT NULL,
  id                  varchar(64) NOT NULL,
  patient_id          varchar(64) NOT NULL,
  encounter_id        varchar(64),
  request_type        varchar(16) NOT NULL DEFAULT 'laboratory',
  study               text        NOT NULL,
  indication          text,
  diagnosis           text,
  allergies_to_verify jsonb       NOT NULL DEFAULT '[]',
  priority            varchar(10) NOT NULL DEFAULT 'routine',
  instructions        text,
  status              varchar(10) NOT NULL DEFAULT 'approved' CHECK (status IN ('draft', 'requested', 'approved', 'exported', 'resulted', 'cancelled')),
  draft_id            varchar(64),
  source_event_id     varchar(64),
  approved_by         text,
  exported_at         timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_invreq_visit ON investigation_requests (tenant_id, patient_id, encounter_id, status);

CREATE TABLE referrals (
  tenant_id        varchar(32) NOT NULL,
  id               varchar(64) NOT NULL,
  patient_id       varchar(64) NOT NULL,
  encounter_id     varchar(64),
  specialty        text        NOT NULL,
  specialist       text,
  question         text,
  history          text,
  urgency          varchar(10) NOT NULL DEFAULT 'routine',
  status           varchar(12) NOT NULL DEFAULT 'sent' CHECK (status IN ('queued', 'sent', 'acknowledged', 'completed', 'cancelled')),
  draft_id         varchar(64),
  approved_by      text,
  sent_at          timestamptz,
  acknowledged_at  timestamptz,
  completed_at     timestamptz,
  response_summary text,
  consult_event_id varchar(64),        -- the referral_consult event with the specialist's answer
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, consult_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (status <> 'completed' OR completed_at IS NOT NULL)
);
CREATE INDEX ix_referrals_visit ON referrals (tenant_id, patient_id, encounter_id, status);

CREATE TABLE document_requests (
  tenant_id           varchar(32) NOT NULL,
  id                  varchar(64) NOT NULL,
  patient_id          varchar(64) NOT NULL,
  encounter_id        varchar(64),
  request_type        varchar(16) NOT NULL DEFAULT 'records',
  records_requested   jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(records_requested) = 'array'),
  recipient           text,
  justification       text,
  due_at              timestamptz,
  status              varchar(10) NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'sent', 'overdue', 'exported', 'matched', 'cancelled')),
  matched_document_id varchar(64),
  draft_id            varchar(64),
  approved_by         text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, matched_document_id, patient_id) REFERENCES documents (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_docreq_visit ON document_requests (tenant_id, patient_id, encounter_id, status);

-- F6 medicine reconciliation: one clinician decision per discrepancy. The decision is also a
-- reconciliation_decision event, which the projector turns into a medication_facts 'decision'.
CREATE TABLE f06_reconciliation_decisions (
  tenant_id      varchar(32) NOT NULL,
  id             varchar(64) NOT NULL,
  patient_id     varchar(64) NOT NULL,
  encounter_id   varchar(64) NOT NULL,
  discrepancy_id text        NOT NULL,
  decision       varchar(10) NOT NULL CHECK (decision IN ('continue', 'hold', 'stop', 'change')),
  note           text        NOT NULL DEFAULT '',
  decided_by     text        NOT NULL,
  decided_at     timestamptz NOT NULL DEFAULT now(),
  fingerprint    text        NOT NULL DEFAULT '',     -- facts the decision was made on; a change reopens the item
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_f06_visit ON f06_reconciliation_decisions (tenant_id, patient_id, encounter_id, discrepancy_id, decided_at DESC);

-- ─────────────────────────────────────────────────────────────── billing (F12 claims, F13 leakage)
-- The hospital's price list. Per tenant: every hospital has its own prices.
CREATE TABLE tariff_items (
  tenant_id   varchar(32) NOT NULL REFERENCES tenants (id),
  code        varchar(32) NOT NULL,
  description text        NOT NULL,
  kind        varchar(14) NOT NULL CHECK (kind IN ('procedure', 'medication', 'investigation', 'consult', 'bed_day')),
  unit_price  numeric(12, 2) NOT NULL DEFAULT 0 CHECK (unit_price >= 0),
  PRIMARY KEY (tenant_id, code)
);

-- Money is numeric(12,2), not float: sums of bill lines must be exact.
CREATE TABLE bill_line_items (
  tenant_id               varchar(32) NOT NULL,
  id                      varchar(64) NOT NULL,
  patient_id              varchar(64) NOT NULL,
  encounter_id            varchar(64),
  code                    varchar(32),
  description             text,
  amount                  numeric(12, 2) NOT NULL DEFAULT 0,
  expected_amount         numeric(12, 2),
  documentation_event_ids varchar(64)[] NOT NULL DEFAULT '{}',
  billed_at               timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_bill_visit ON bill_line_items (tenant_id, patient_id, encounter_id, code);

CREATE TABLE claim_reviews (
  tenant_id    varchar(32) NOT NULL,
  id           varchar(64) NOT NULL,
  patient_id   varchar(64) NOT NULL,
  encounter_id varchar(64),
  status       varchar(24) NOT NULL DEFAULT 'draft',      -- from claim_prep(): needs_clarification, on_hold ...
  prepared_at  timestamptz,
  reviewed_by  text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
);

-- Usage credits: one account per hospital and an append-only ledger.
CREATE TABLE credit_account (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  id         varchar(32) NOT NULL,
  pack_size  integer     NOT NULL DEFAULT 5000 CHECK (pack_size > 0),
  balance    integer     NOT NULL CHECK (balance >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id)
);

CREATE TABLE credit_ledger (
  tenant_id     varchar(32) NOT NULL REFERENCES tenants (id),
  id            varchar(64) NOT NULL,
  operation     text        NOT NULL,       -- a key of credits.SCHEDULE, or a top-up
  units         integer     NOT NULL,
  balance_after integer     NOT NULL CHECK (balance_after >= 0),
  feature       varchar(16),
  mode          varchar(16),
  llm_call_id   varchar(64),
  patient_id    varchar(64),                -- no foreign key: an intake is charged before the patient exists
  actor         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX ix_credit_ledger_time ON credit_ledger (tenant_id, created_at DESC);

-- ─────────────────────────────────────────────────────────────── capture, AI and integration
-- Stored files: the contents of every uploaded or generated file (documents, signed notes, intake
-- recordings and their metadata). The key is the relative path documents.path and intake_captures.path
-- hold. Same table as alembic/sql/0008_stored_files.sql.
CREATE TABLE stored_files (
  tenant_id   varchar(32) NOT NULL REFERENCES tenants (id),
  key         text        NOT NULL CHECK (key ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*$' AND key !~ '(^|/)\.+(/|$)'),
  mime        text,
  content     bytea,                 -- empty only for an object row (storage = 'object'), see alembic 0012
  size_bytes  bigint      NOT NULL CHECK (size_bytes >= 0),
  sha256      char(64)    NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at  timestamptz NOT NULL DEFAULT now(),
  storage     text        NOT NULL DEFAULT 'db' CHECK (storage IN ('db', 'object')),
  object_key  text,                  -- <tenant id>/<random>, made by the server
  enc_key_id  text,
  verified_at timestamptz,
  PRIMARY KEY (tenant_id, key),
  CONSTRAINT stored_files_location CHECK (
    (storage = 'db' AND content IS NOT NULL AND size_bytes = octet_length(content))
    OR (storage = 'object' AND object_key IS NOT NULL AND enc_key_id IS NOT NULL)),
  CONSTRAINT stored_files_object_key_shape CHECK (
    object_key IS NULL
    OR (object_key ~ '^[A-Za-z0-9_-]{1,32}/[0-9a-f]{32}$' AND split_part(object_key, '/', 1) = tenant_id))
);
CREATE UNIQUE INDEX ux_stored_files_object_key ON stored_files (object_key) WHERE object_key IS NOT NULL;

-- Intake captures: the recording or document taken at the front desk, before the patient is
-- registered. The metadata is a row; the file itself is a stored_files row under the relative path.
-- Consent is required for audio (434116c 6.1).
CREATE TABLE intake_captures (
  tenant_id     varchar(32) NOT NULL REFERENCES tenants (id),
  id            varchar(32) NOT NULL CHECK (id ~ '^itk_[0-9a-f]{12}$'),
  kind          varchar(10) NOT NULL CHECK (kind IN ('audio', 'document')),
  filename      text,
  mime          text,
  path          text CHECK (path IS NULL OR (path ~ '^[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+)+$' AND path !~ '(^|/)\.+(/|$)')),
  doc_type      text,
  status        varchar(10) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'ready', 'failed', 'used')),
  fields        jsonb       NOT NULL DEFAULT '{}',     -- name, age, sex, phone, address, allergies, problems read from it
  method        text,
  error         text,
  audio_id      varchar(64),
  consent_by    text,
  consent_at    timestamptz,
  patient_id    varchar(64),                -- set once the capture is used to register a patient
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (kind <> 'audio' OR (consent_by IS NOT NULL AND consent_at IS NOT NULL))
);

-- Asynchronous transcription. A recording made at intake has no patient yet: the code stores
-- patient_id 'intake:<id>' today; here that is intake_id with patient_id NULL, so the patient key stays real.
CREATE TABLE transcription_jobs (
  tenant_id                 varchar(32) NOT NULL,
  audio_id                  varchar(64) NOT NULL,
  patient_id                varchar(64),
  encounter_id              varchar(64),
  intake_id                 varchar(32),
  feature                   varchar(8)  NOT NULL DEFAULT 'F1',
  role                      text,
  company_id                integer     NOT NULL DEFAULT 1,
  upload_filename           text        NOT NULL,
  content_type              text        NOT NULL,
  submitted_by              text        NOT NULL,
  job_id                    text,
  job_status                varchar(10) NOT NULL DEFAULT 'queued' CHECK (job_status IN ('queued', 'running', 'succeeded', 'failed')),
  job_error                 text,
  delivery_state            varchar(16) NOT NULL DEFAULT 'pending',
  delivery_attempts         integer     NOT NULL DEFAULT 0,
  delivery_last_http_status integer,
  delivery_last_error       text,
  delivery_hims_reply       text,
  delivery_delivered_at     timestamptz,
  delivery_next_attempt_at  timestamptz,
  transcript_event_id       varchar(64),
  draft_id                  varchar(64),
  note_content              text,
  needs_review              text,
  raw_response              text,
  credit_charged            boolean     NOT NULL DEFAULT false,
  created_at                timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now(),
  callback_received_at      timestamptz,
  last_status_checked_at    timestamptz,
  PRIMARY KEY (tenant_id, audio_id),
  UNIQUE (tenant_id, transcript_event_id),
  UNIQUE (tenant_id, draft_id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, intake_id) REFERENCES intake_captures (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, transcript_event_id) REFERENCES timeline_events (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, draft_id) REFERENCES drafts (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (patient_id IS NOT NULL OR intake_id IS NOT NULL)
);
CREATE INDEX ix_transcription_status ON transcription_jobs (tenant_id, job_status, delivery_state);

-- Every model call: prompt version and hash, inputs, outputs, cost. Holds patient text, so it is tenant data.
CREATE TABLE llm_calls (
  tenant_id         varchar(32) NOT NULL REFERENCES tenants (id),
  id                varchar(64) NOT NULL,
  feature           varchar(16) NOT NULL,
  prompt_version    text        NOT NULL,
  prompt_hash       text,
  model             text,
  temperature       real,
  context_hash      text,
  request_json      jsonb       NOT NULL DEFAULT '{}',
  response_json     jsonb       NOT NULL DEFAULT '{}',
  status            varchar(16) NOT NULL DEFAULT 'ok',
  validation_errors jsonb       NOT NULL DEFAULT '[]',
  latency_ms        integer     NOT NULL DEFAULT 0,
  input_tokens      integer     NOT NULL DEFAULT 0,
  output_tokens     integer     NOT NULL DEFAULT 0,
  mode              varchar(16) NOT NULL DEFAULT 'cached',
  created_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX ix_llm_calls_feature ON llm_calls (tenant_id, feature, created_at DESC);

-- Who did what. Append-only: the trigger refuses UPDATE and TRUNCATE always, and DELETE unless the
-- tenant is explicitly a demo tenant (the demo reset still clears a demo tenant). seq, prev_hash and
-- row_hash form a per-hospital SHA-256 chain (app/audit_chain.py); they are NULL on legacy entries.
CREATE TABLE audit_entries (
  tenant_id   varchar(32) NOT NULL REFERENCES tenants (id),
  id          varchar(64) NOT NULL,
  actor_type  varchar(12) NOT NULL DEFAULT 'user',
  actor_name  text,
  action      text        NOT NULL,
  entity_type text,
  entity_id   text,
  patient_id  varchar(64),                  -- no foreign key: audit outlives what it describes
  before      jsonb       NOT NULL DEFAULT '{}',
  after       jsonb       NOT NULL DEFAULT '{}',
  meta        jsonb       NOT NULL DEFAULT '{}',
  created_at  timestamptz NOT NULL DEFAULT now(),
  seq         bigint,
  prev_hash   bytea,
  row_hash    bytea,
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX ix_audit_patient ON audit_entries (tenant_id, patient_id, created_at DESC);
CREATE UNIQUE INDEX ux_audit_seq ON audit_entries (tenant_id, seq) WHERE seq IS NOT NULL;

-- Same as alembic/sql/0011_audit_integrity.sql: a missing or unreadable tenants row refuses the DELETE.
CREATE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  env text;
BEGIN
  IF TG_OP IN ('UPDATE', 'TRUNCATE') THEN
    RAISE EXCEPTION 'audit entries cannot be changed or truncated' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT environment INTO env FROM tenants WHERE id = OLD.tenant_id;
  IF env IS DISTINCT FROM 'demo' THEN
    RAISE EXCEPTION 'audit entries can be deleted only in a demo hospital' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER trg_audit_append_only BEFORE UPDATE OR DELETE ON audit_entries
  FOR EACH ROW EXECUTE FUNCTION audit_append_only();
CREATE TRIGGER trg_audit_no_truncate BEFORE TRUNCATE ON audit_entries
  FOR EACH STATEMENT EXECUTE FUNCTION audit_append_only();

-- S17 hospital-system link: what came in, and FHIR resources waiting to go out.
CREATE TABLE integration_syncs (
  tenant_id   varchar(32) NOT NULL REFERENCES tenants (id),
  id          varchar(64) NOT NULL,
  system      text        NOT NULL,
  kind        varchar(8)  NOT NULL DEFAULT 'inbound' CHECK (kind IN ('inbound', 'pull')),
  status      varchar(8)  NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'partial', 'failed')),
  created     integer     NOT NULL DEFAULT 0,
  skipped     integer     NOT NULL DEFAULT 0,
  errors      integer     NOT NULL DEFAULT 0,
  detail      jsonb       NOT NULL DEFAULT '[]',
  patient_id  varchar(64),
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  PRIMARY KEY (tenant_id, id)
);

CREATE TABLE outbound_messages (
  tenant_id       varchar(32) NOT NULL REFERENCES tenants (id),
  id              varchar(64) NOT NULL,
  system          text        NOT NULL DEFAULT 'hospital',
  resource_type   text        NOT NULL,
  payload         json        NOT NULL,     -- json, not jsonb: these exact bytes are sent
  status          varchar(16) NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sent', 'failed', 'not_configured')),
  attempts        integer     NOT NULL DEFAULT 0,
  last_error      text,
  patient_id      varchar(64),
  source_event_id varchar(64),
  created_at      timestamptz NOT NULL DEFAULT now(),
  sent_at         timestamptz,
  next_attempt_at timestamptz,
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX ix_outbound_due ON outbound_messages (tenant_id, status, next_attempt_at) WHERE status IN ('queued', 'failed');

-- ─────────────────────────────────────────────────────────────── signed-in sessions
-- One row per signed-in browser. The cookie carries a random 256-bit id; only its SHA-256 is stored.
-- Logout, a password change or deactivating the user revokes the row, so a copied cookie stops working.
-- No IP address or user agent is kept. Runtime only: never seeded. Same table as
-- alembic/sql/0009_user_sessions.sql, with 0014's reauth_at and 'mfa_reset' reason, 0015's role and auth_method,
-- and 0016's passkey sign-in method and 'passkey_removed' reason.
CREATE TABLE user_sessions (
  tenant_id      varchar(32) NOT NULL REFERENCES tenants (id),
  id_hash        bytea       NOT NULL CHECK (octet_length(id_hash) = 32),
  user_id        varchar(64) NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at   timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz NOT NULL,
  revoked_at     timestamptz,
  revoked_reason text        CONSTRAINT user_sessions_revoked_reason_check
                             CHECK (revoked_reason IN ('logout', 'password_change', 'deactivated', 'mfa_reset',
                                                       'role_change', 'signed_out_elsewhere', 'passkey_removed')),
  reauth_at      timestamptz,            -- password re-entered: high-risk Admin actions open for 5 minutes (0014)
  role           varchar(32) CONSTRAINT user_sessions_role_check
                             CHECK (role IN ('doctor', 'senior_doctor', 'junior_doctor', 'nurse')),  -- granted at sign-in (0015)
  auth_method    text        CONSTRAINT user_sessions_auth_method_check
                             CHECK (auth_method IN ('password', 'password_totp', 'password_backup_code',
                                                    'password_passkey', 'local_demo')),  -- 0015, 0016
  PRIMARY KEY (tenant_id, id_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at),
  CHECK ((revoked_at IS NULL) = (revoked_reason IS NULL))
);
CREATE INDEX ix_user_sessions_user ON user_sessions (tenant_id, user_id) WHERE revoked_at IS NULL;

-- ─────────────────────────────────────────────────────────────── recently viewed patients
-- One row per staff member and patient they opened; viewed_at moves forward on each view. IDs and a time
-- only. Never trimmed (the production login has no DELETE): the app reads the newest 20. Runtime only:
-- never seeded. Same table as alembic/sql/0013_recent_patients.sql.
CREATE TABLE recent_patients (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  viewed_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id, patient_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_recent_patients_user ON recent_patients (tenant_id, user_id, viewed_at DESC);

-- ─────────────────────────────────────────────────────────────── authentication, Phase 2
-- Runtime only: never seeded. Same tables as alembic/sql/0014_auth_phase2.sql. No secret in the clear: the
-- seed is AES-256-GCM ciphertext, codes are SHA-256 hashes, throttle keys are keyed hashes of the name.
-- One authenticator app per person. A reset clears the seed and keeps the row.
CREATE TABLE mfa_factors (
  tenant_id    varchar(32) NOT NULL REFERENCES tenants (id),
  user_id      varchar(64) NOT NULL,
  secret_enc   bytea,
  key_id       varchar(32),
  last_step    bigint,                 -- the last 30-second step accepted: a code is never accepted twice
  confirmed_at timestamptz,
  PRIMARY KEY (tenant_id, user_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK ((secret_enc IS NULL) = (key_id IS NULL)),
  CHECK (confirmed_at IS NULL OR secret_enc IS NOT NULL)
);

-- Ten single-use codes per person, SHA-256 of 80 random bits each; used_at also marks codes replaced by new ones.
CREATE TABLE mfa_backup_codes (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  code_hash  bytea       NOT NULL CHECK (octet_length(code_hash) = 32),
  user_id    varchar(64) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, code_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_mfa_backup_codes_user ON mfa_backup_codes (tenant_id, user_id) WHERE used_at IS NULL;

-- A one-time code an Admin hands over in person: SHA-256 of 32 random bytes, 15 minutes, single use.
CREATE TABLE password_reset_codes (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  code_hash  bytea       NOT NULL CHECK (octet_length(code_hash) = 32),
  user_id    varchar(64) NOT NULL,
  issued_by  varchar(64) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, code_hash),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at)
);
CREATE INDEX ix_password_reset_codes_user ON password_reset_codes (tenant_id, user_id) WHERE used_at IS NULL;

-- Sign-in failure counters shared by every worker (services/login_limits.py). Times are Unix seconds.
CREATE TABLE login_throttle (
  tenant_id    varchar(32)      NOT NULL REFERENCES tenants (id),
  kind         varchar(8)       NOT NULL CHECK (kind IN ('account', 'device')),
  key_hash     bytea            NOT NULL CHECK (octet_length(key_hash) = 32),
  failures     integer          NOT NULL DEFAULT 0 CHECK (failures >= 0),
  last_failure double precision NOT NULL DEFAULT 0,
  locked_until double precision NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id, kind, key_hash)
);

-- ─────────────────────────────────────────────────────────────── passkeys, Phase 3 D
-- Runtime only: never seeded. Same tables as alembic/sql/0016_passkeys.sql. Public keys and counters only.
-- One row per passkey. status: active; review (blocked: its signature counter went backwards); removed.
CREATE TABLE passkey_credentials (
  tenant_id      varchar(32) NOT NULL REFERENCES tenants (id),
  id             varchar(32) NOT NULL,
  user_id        varchar(64) NOT NULL,
  credential_id  bytea       NOT NULL CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  public_key     bytea       NOT NULL CHECK (octet_length(public_key) BETWEEN 1 AND 4096),
  sign_count     bigint      NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  transports     text,
  attachment     varchar(16) NOT NULL CHECK (attachment IN ('platform', 'cross-platform')),
  aaguid         varchar(36),
  name           varchar(64) NOT NULL,
  status         varchar(8)  NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'review', 'removed')),
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_used_at   timestamptz,
  flagged_at     timestamptz,
  removed_at     timestamptz,
  removed_reason varchar(16) CHECK (removed_reason IN ('user', 'mfa_reset', 'policy')),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, credential_id),  -- one passkey can never belong to two people
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK ((status = 'removed') = (removed_at IS NOT NULL)),
  CHECK ((removed_at IS NULL) = (removed_reason IS NULL)),
  CHECK (status <> 'review' OR flagged_at IS NOT NULL)
);
CREATE INDEX ix_passkey_credentials_user ON passkey_credentials (tenant_id, user_id) WHERE status <> 'removed';

-- A challenge: 32 random bytes for one person and one purpose, five minutes, used once (used_at set before verifying).
CREATE TABLE passkey_challenges (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  id         varchar(32) NOT NULL,
  user_id    varchar(64) NOT NULL,
  purpose    varchar(8)  NOT NULL CHECK (purpose IN ('register', 'sign_in')),
  challenge  bytea       NOT NULL CHECK (octet_length(challenge) = 32),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at    timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (expires_at > created_at)
);
CREATE INDEX ix_passkey_challenges_user ON passkey_challenges (tenant_id, user_id) WHERE used_at IS NULL;

-- A recorded exception for passkeys stored in the person's own computer (never a shared ward PC): both approvers by
-- name, who must differ, and the reason. Set only by the operator command `python -m app.passkey_exception`.
CREATE TABLE passkey_exceptions (
  tenant_id           varchar(32)  NOT NULL REFERENCES tenants (id),
  user_id             varchar(64)  NOT NULL,
  allowed             boolean      NOT NULL DEFAULT false,
  it_approver         varchar(128),
  department_approver varchar(128),
  reason              text,
  recorded_at         timestamptz  NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (NOT allowed OR (it_approver IS NOT NULL AND department_approver IS NOT NULL AND reason IS NOT NULL
                         AND lower(it_approver) <> lower(department_approver)))
);

-- ─────────────────────────────────────────────────────────────── suspicious-login alerts, Phase 4
-- Runtime only: never seeded. Same table as alembic/sql/0017_security_alerts.sql. Keyed fingerprints and counts only.
CREATE TABLE security_alert_counters (
  tenant_id     varchar(32)      NOT NULL REFERENCES tenants (id),
  rule          varchar(32)      NOT NULL CHECK (rule IN ('sign_in_failed', 'mfa_failed', 'account_failures',
                                                         'mfa_failures', 'password_spraying',
                                                         'break_glass_declared', 'break_glass_frequency')),  -- 0022
  subject       varchar(64)      NOT NULL,
  window_start  double precision NOT NULL DEFAULT 0,
  failures      integer          NOT NULL DEFAULT 0 CHECK (failures >= 0),
  last_at       double precision NOT NULL DEFAULT 0,
  last_alert_at double precision NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id, rule, subject)
);
CREATE INDEX ix_security_alert_counters_recent ON security_alert_counters (tenant_id, rule, last_at);

-- ─────────────────────────────────────────────────────────────── sign-in security notices (ASVS 6.3.5, 6.3.7)
-- Runtime only: never seeded. Same table as alembic/sql/0019_user_notices.sql. Shown to the owner only.
CREATE TABLE user_notices (
  tenant_id    varchar(32) NOT NULL REFERENCES tenants (id),
  id           varchar(64) NOT NULL,
  user_id      varchar(64) NOT NULL,
  kind         varchar(40) NOT NULL CHECK (kind IN ('password_change', 'password_reset', 'password_reset_code_issued',
                                                    'mfa_enrolled', 'mfa_backup_codes_replaced', 'mfa_reset',
                                                    'passkey_registered', 'passkey_removed', 'passkey_blocked_for_review',
                                                    'failed_sign_ins', 'failed_second_step',
                                                    'signed_in_after_failures')),  -- migration 0024
  actor        varchar(16) CHECK (actor IN ('self', 'admin', 'operator')),
  count        integer     NOT NULL DEFAULT 1 CHECK (count >= 1),
  created_at   timestamptz NOT NULL,
  last_at      timestamptz NOT NULL,
  dismissed_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_user_notices_open ON user_notices (tenant_id, user_id, dismissed_at);

-- ─────────────────────────────────────────────────────────────── care-team access, Phase 4 (log only)
-- Runtime only: never seeded. Same tables as alembic/sql/0018_care_team.sql.
CREATE TABLE care_team_assignments (
  tenant_id  varchar(32)  NOT NULL REFERENCES tenants (id),
  id         varchar(64)  NOT NULL,
  user_id    varchar(64)  NOT NULL,
  scope      varchar(16)  NOT NULL CHECK (scope IN ('patient', 'encounter', 'ward')),
  target     varchar(128) NOT NULL CHECK (length(target) > 0),
  kind       varchar(16)  NOT NULL DEFAULT 'primary' CHECK (kind IN ('primary', 'cross_cover')),
  starts_at  timestamptz  NOT NULL,
  ends_at    timestamptz,
  granted_by varchar(128) NOT NULL CHECK (length(granted_by) > 0),
  reason     text,
  created_at timestamptz  NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  CHECK (ends_at IS NULL OR ends_at > starts_at)
);
CREATE INDEX ix_care_team_assignments_user ON care_team_assignments (tenant_id, user_id, scope, target);
CREATE TABLE break_glass_access (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  id         varchar(64) NOT NULL,
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  reason     text        NOT NULL CHECK (length(reason) BETWEEN 10 AND 500),
  started_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL CHECK (expires_at > started_at),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_break_glass_access_user ON break_glass_access (tenant_id, user_id, patient_id);
CREATE TABLE care_team_observations (
  tenant_id  varchar(32) NOT NULL REFERENCES tenants (id),
  user_id    varchar(64) NOT NULL,
  patient_id varchar(64) NOT NULL,
  first_seen timestamptz NOT NULL,
  last_seen  timestamptz NOT NULL,
  hits       integer     NOT NULL DEFAULT 1 CHECK (hits > 0),
  PRIMARY KEY (tenant_id, user_id, patient_id)
);

-- ─────────────────────────────────────────────────────────────── row-level security
-- Every table with tenant_id is visible only to the tenant named in the session setting
-- app.tenant_id (SET LOCAL app.tenant_id = '...' at the start of each request transaction).
DO $$
DECLARE t text;
BEGIN
  FOR t IN SELECT table_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name = 'tenant_id'
             AND table_name IN (SELECT tablename FROM pg_tables WHERE schemaname = 'public')
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                     USING (tenant_id = current_setting('app.tenant_id', true))
                     WITH CHECK (tenant_id = current_setting('app.tenant_id', true))$p$, t);
  END LOOP;
END $$;

-- tenants is keyed by id, not tenant_id, so the loop above skips it: a hospital sees only its own row.
-- Same as alembic/sql/0010_tenants_rls.sql. Foreign keys to tenants(id) bypass row-level security.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants
  USING (id = current_setting('app.tenant_id', true))
  WITH CHECK (id = current_setting('app.tenant_id', true));

COMMIT;
