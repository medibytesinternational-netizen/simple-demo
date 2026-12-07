-- Scale check: clones the seeded patient N times (default 20000) so per-patient queries can be timed
-- against a realistically sized table. Run on a throwaway database after the seed load, as superuser:
--   psql -v n=20000 -f scale_check.sql
\set ON_ERROR_STOP on
\if :{?n}
\else
  \set n 20000
\endif
SET app.tenant_id = 'demo_hospital';
SET client_min_messages = warning;

CREATE TEMP TABLE clone AS SELECT g, 'c' || g || '_' AS p FROM generate_series(1, :n) g;

INSERT INTO patients (tenant_id, id, mrn, name, age, sex, code_status)
SELECT tenant_id, c.p || id, 'MB-C' || c.g, name, age, sex, code_status FROM patients, clone c WHERE id = 'pat_ravi';
INSERT INTO encounters (tenant_id, id, patient_id, kind, ward, bed, attending_name, admitted_at, discharged_at, status)
SELECT tenant_id, c.p || id, c.p || patient_id, kind, ward, bed, attending_name, admitted_at, discharged_at, status
FROM encounters, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO timeline_events (tenant_id, id, patient_id, encounter_id, type, subtype, title, body_text, payload, source,
                             author_type, author_name, status, confidence, supersedes_event_id, occurred_at)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, type, subtype, title, body_text, payload, source,
       author_type, author_name, status, confidence, c.p || supersedes_event_id, occurred_at
FROM timeline_events, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO notes (tenant_id, event_id, patient_id, encounter_id, event_status, note_type, feature, format, signed_by_name, signed_at)
SELECT tenant_id, c.p || event_id, c.p || patient_id, c.p || encounter_id, event_status, note_type, feature, format, signed_by_name, signed_at
FROM notes, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO note_claims (tenant_id, id, note_event_id, patient_id, section, ordinal, text, origin, source_event_ids)
SELECT tenant_id, c.p || id, c.p || note_event_id, c.p || patient_id, section, ordinal, text, origin, source_event_ids
FROM note_claims, clone c WHERE patient_id = 'pat_ravi';

INSERT INTO allergy_facts (tenant_id, id, patient_id, encounter_id, source_event_id, assertion, provenance, verification,
                           projector_version, effective_at, substance_concept_id, substance_text, reaction)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, assertion, provenance, verification,
       projector_version, effective_at, substance_concept_id, substance_text, reaction FROM allergy_facts, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO medication_facts (tenant_id, id, patient_id, encounter_id, source_event_id, provenance, projector_version, effective_at,
                              fact_kind, drug_concept_id, drug_text, dose, route, frequency, indication, context, action, status, due_at)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, provenance, projector_version, effective_at,
       fact_kind, drug_concept_id, drug_text, dose, route, frequency, indication, context, action, status, due_at
FROM medication_facts, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO condition_facts (tenant_id, id, patient_id, encounter_id, source_event_id, source_claim_id, provenance, projector_version,
                             effective_at, condition_text, role)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, c.p || source_claim_id, provenance,
       projector_version, effective_at, condition_text, role FROM condition_facts, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO observation_facts (tenant_id, id, patient_id, encounter_id, source_event_id, provenance, projector_version, effective_at,
                               category, code_concept_id, label, value_num, value_text, unit, ref_low, ref_high, ref_text, flag, review_status, device)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, provenance, projector_version, effective_at,
       category, code_concept_id, label, value_num, value_text, unit, ref_low, ref_high, ref_text, flag, review_status, device
FROM observation_facts, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO procedure_facts (tenant_id, id, patient_id, encounter_id, source_event_id, provenance, projector_version, effective_at, procedure_text, billing_code)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, provenance, projector_version, effective_at,
       procedure_text, billing_code FROM procedure_facts, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO order_facts (tenant_id, id, patient_id, encounter_id, source_event_id, provenance, projector_version, effective_at,
                         order_kind, target_text, priority, status, request_ref)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, c.p || source_event_id, provenance, projector_version, effective_at,
       order_kind, target_text, priority, status, request_ref FROM order_facts, clone c WHERE patient_id = 'pat_ravi';
-- The workflow tables, which discharge_pending reads for open requests.
INSERT INTO investigation_requests (tenant_id, id, patient_id, encounter_id, request_type, study, priority, status, created_at)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, request_type, study, priority, status, created_at
FROM investigation_requests, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO referrals (tenant_id, id, patient_id, encounter_id, specialty, urgency, status, sent_at, created_at)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, specialty, urgency, status, sent_at, created_at
FROM referrals, clone c WHERE patient_id = 'pat_ravi';
INSERT INTO document_requests (tenant_id, id, patient_id, encounter_id, request_type, records_requested, due_at, status, created_at)
SELECT tenant_id, c.p || id, c.p || patient_id, c.p || encounter_id, request_type, records_requested, due_at, status, created_at
FROM document_requests, clone c WHERE patient_id = 'pat_ravi';
ANALYZE;

\echo 'row counts'
SELECT 'timeline_events' AS t, count(*) FROM timeline_events UNION ALL
SELECT 'all fact tables', (SELECT count(*) FROM allergy_facts) + (SELECT count(*) FROM medication_facts) + (SELECT count(*) FROM condition_facts)
  + (SELECT count(*) FROM observation_facts) + (SELECT count(*) FROM procedure_facts) + (SELECT count(*) FROM order_facts) UNION ALL
SELECT 'note_claims', count(*) FROM note_claims UNION ALL
SELECT 'request rows (3 workflow tables)', (SELECT count(*) FROM investigation_requests) + (SELECT count(*) FROM referrals)
  + (SELECT count(*) FROM document_requests);

\timing on
\echo 'per-patient queries on one cloned patient (the shape every page load uses)'
SELECT count(*) AS rule_rows FROM rule_results WHERE patient_id = 'c777_pat_ravi';
SELECT count(*) AS med_changes FROM discharge_medication_changes WHERE patient_id = 'c777_pat_ravi';
SELECT count(*) AS pending FROM discharge_pending WHERE patient_id = 'c777_pat_ravi';
SELECT count(*) AS claim_hits FROM note_claims WHERE patient_id = 'c777_pat_ravi' AND search @@ websearch_to_tsquery('english', 'metformin');
\timing off
