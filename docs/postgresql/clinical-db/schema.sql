-- MediBytes clinical database: core, notes, structured facts, concepts, findings.
-- Design artefact for team-lead review (see ../MediBytes-Clinical-Database-Design.md).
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
-- Allergies and problems are no longer JSON lists on the patient: they are allergy_facts and
-- condition_facts, each traceable to the event that recorded them.
CREATE TABLE patients (
  tenant_id          varchar(32) NOT NULL REFERENCES tenants (id),
  id                 varchar(64) NOT NULL,
  mrn                varchar(32) NOT NULL,
  name               text        NOT NULL CHECK (btrim(name) <> ''),
  age                integer     NOT NULL CHECK (age BETWEEN 0 AND 130),
  sex                text        NOT NULL CHECK (btrim(sex) <> ''),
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
  path            text CHECK (path IS NULL OR (path ~ '^[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+)+$' AND path !~ '(^|/)\.+(/|$)')),
  file_sha256     char(64) CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  file_size_bytes bigint CHECK (file_size_bytes >= 0),
  uploaded_at     timestamptz NOT NULL DEFAULT now(),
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
  approved_by_user_id varchar(64),
  approved_at         timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, id, patient_id),
  UNIQUE (tenant_id, id, patient_id, encounter_id, status),     -- target for notes (status follows by cascade)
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
  encounter_id      varchar(64) NOT NULL,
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
  FOREIGN KEY (tenant_id, event_id, patient_id, encounter_id, event_status)
    REFERENCES timeline_events (tenant_id, id, patient_id, encounter_id, status) ON UPDATE CASCADE ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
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
  category          varchar(14) NOT NULL CHECK (category IN ('vital', 'lab', 'ventilator', 'infusion', 'intake_output', 'neuro', 'lines', 'skin', 'other')),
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

-- Investigation requests, referrals and record requests: things asked for that may still be pending.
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
CREATE INDEX ix_order_open ON order_facts (tenant_id, patient_id, encounter_id) WHERE status IN ('requested', 'sent', 'overdue');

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

-- ─────────────────────────────────────────────────────────────── current state
-- The one definition of "current": the source event is approved (not superseded), and for
-- facts that replace each other, the newest fact for the same key wins.

CREATE VIEW current_allergies WITH (security_invoker = true) AS
SELECT f.* FROM allergy_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved' AND f.verification <> 'refuted';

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

COMMIT;
