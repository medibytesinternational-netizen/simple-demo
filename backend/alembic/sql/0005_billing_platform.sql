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
-- Intake captures: the recording or document taken at the front desk, before the patient is
-- registered. Today a meta.json file per capture (services/intake.py); here a row, and the file
-- itself stays in storage under a relative path. Consent is required for audio (434116c 6.1).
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

-- Who did what. Append-only in production: the trigger refuses updates and deletes when the
-- tenant is a production tenant (the demo reset still clears a demo tenant).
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
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX ix_audit_patient ON audit_entries (tenant_id, patient_id, created_at DESC);

CREATE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT environment FROM tenants WHERE id = OLD.tenant_id) = 'production' THEN
    RAISE EXCEPTION 'audit entries are append-only in production' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;
CREATE TRIGGER trg_audit_append_only BEFORE UPDATE OR DELETE ON audit_entries
  FOR EACH ROW EXECUTE FUNCTION audit_append_only();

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
