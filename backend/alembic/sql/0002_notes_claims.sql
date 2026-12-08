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
