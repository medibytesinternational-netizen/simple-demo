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
