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
