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
  completed_at           timestamptz,
  created_by             text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, patient_id) REFERENCES patients (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, encounter_id, patient_id) REFERENCES encounters (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, source_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, completion_event_id, patient_id) REFERENCES timeline_events (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY (tenant_id, accepted_from_draft_id, patient_id) REFERENCES drafts (tenant_id, id, patient_id) DEFERRABLE INITIALLY DEFERRED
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
