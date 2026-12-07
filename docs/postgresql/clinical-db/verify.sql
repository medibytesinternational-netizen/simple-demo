-- Verification: compares the SQL rules and discharge views with what today's Python code returns for
-- the seeded rehearsal patient (pat_ravi / enc_ipd_1), then tests the write-once trigger, the
-- notes status cascade, row-level security and claim search.
-- Run after schema.sql, queries.sql and the projected seed load. Any failure raises and stops.
--
-- Expected values come from the current code on a freshly seeded database (2026-12-07):
--   claim_prep() contradictions:  contradiction_allergy [evt_seed_allergy, evt_seed_nursing_contradiction]
--                                 contradiction_plan_metformin [evt_seed_round, evt_seed_med_metformin]
--   rules.py alerts:              R1 [evt_seed_med_metformin, evt_seed_lab_egfr]
--                                 R2 [evt_seed_med_flucloxacillin]
--                                 R3 [evt_seed_lab_creatinine]
--                                 R4 [evt_seed_med_warfarin, evt_seed_med_ibuprofen]
--                                 R5 [evt_seed_nursing_contradiction, evt_seed_allergy]
--                                 R6 [evt_seed_round, evt_seed_med_metformin]
--   get_state() active_meds:      Amlodipine, Flucloxacillin, Ibuprofen, Metformin, Warfarin
--   get_state() home_meds:        Amlodipine, Atorvastatin, Ibuprofen, Metformin, Warfarin
--   F9 pending_results:           Creatinine (unreviewed) only

\set ON_ERROR_STOP on
SET app.tenant_id = 'demo_hospital';

CREATE FUNCTION pg_temp.expect(label text, ok boolean) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
  IF NOT ok THEN RAISE EXCEPTION 'FAIL: %', label; END IF;
  RETURN 'PASS  ' || label;
END $$;

-- The evidence of a rule, as a sorted set, so the order of ids does not matter.
CREATE FUNCTION pg_temp.evidence(rule text) RETURNS text[] LANGUAGE sql AS $$
  SELECT array_agg(DISTINCT x ORDER BY x)::text[] FROM rule_results, unnest(evidence_event_ids) x WHERE rule_code = rule
$$;

\echo '── contradiction rules vs today''s code'
SELECT pg_temp.expect('allergy_vs_nka = claims contradiction_allergy = R5',
  pg_temp.evidence('allergy_vs_nka') = ARRAY['evt_seed_allergy', 'evt_seed_nursing_contradiction']);
SELECT pg_temp.expect('hold_vs_active_order = claims contradiction_plan_metformin = R6',
  pg_temp.evidence('hold_vs_active_order') = ARRAY['evt_seed_med_metformin', 'evt_seed_round']);
SELECT pg_temp.expect('allergy_vs_order covers R2 (and also cites the allergy record)',
  pg_temp.evidence('allergy_vs_order') = ARRAY['evt_seed_allergy', 'evt_seed_med_flucloxacillin']);
SELECT pg_temp.expect('interaction = R4',
  pg_temp.evidence('interaction') = ARRAY['evt_seed_med_ibuprofen', 'evt_seed_med_warfarin']);
SELECT pg_temp.expect('renal_limit = R1',
  pg_temp.evidence('renal_limit') = ARRAY['evt_seed_lab_egfr', 'evt_seed_med_metformin']);
SELECT pg_temp.expect('unreviewed_abnormal = R3',
  pg_temp.evidence('unreviewed_abnormal') = ARRAY['evt_seed_lab_creatinine']);
SELECT pg_temp.expect('exactly 6 rule results, one per rule',
  (SELECT count(*) FROM rule_results) = 6 AND (SELECT count(DISTINCT rule_code) FROM rule_results) = 6);

\echo '── current medicines vs get_state()'
SELECT pg_temp.expect('active inpatient orders = get_state active_meds',
  (SELECT array_agg(drug_text ORDER BY drug_text) FROM current_medication_orders
    WHERE encounter_id = 'enc_ipd_1' AND context = 'inpatient' AND status <> 'stopped')
  = ARRAY['Amlodipine', 'Flucloxacillin', 'Ibuprofen', 'Metformin', 'Warfarin']);
SELECT pg_temp.expect('home orders = get_state home_meds',
  (SELECT array_agg(drug_text ORDER BY drug_text) FROM current_medication_orders
    WHERE encounter_id = 'enc_ipd_1' AND context = 'home' AND status <> 'stopped')
  = ARRAY['Amlodipine', 'Atorvastatin', 'Ibuprofen', 'Metformin', 'Warfarin']);

\echo '── discharge sections'
SELECT pg_temp.expect('medication changes: Flucloxacillin new, Atorvastatin not continued, 4 continued',
  (SELECT array_agg(drug || ':' || change ORDER BY drug) FROM discharge_medication_changes WHERE encounter_id = 'enc_ipd_1')
  = ARRAY['Amlodipine:continued', 'Atorvastatin:not_continued', 'Flucloxacillin:new', 'Ibuprofen:continued',
          'Metformin:continued', 'Warfarin:continued']);
SELECT pg_temp.expect('pending includes F9''s unreviewed Creatinine',
  EXISTS (SELECT 1 FROM discharge_pending WHERE kind = 'unreviewed_result' AND item = 'Creatinine'));
SELECT pg_temp.expect('pending also lists the open renal ultrasound and overdue pre-auth letter (F9 misses both)',
  (SELECT count(*) FROM discharge_pending WHERE encounter_id = 'enc_ipd_1') = 3);
SELECT pg_temp.expect('diagnoses de-duplicated across consult and admission notes',
  (SELECT array_agg(condition_text ORDER BY condition_text) FROM discharge_diagnoses WHERE encounter_id = 'enc_ipd_1')
  = ARRAY['CKD stage 3b', 'Right lower leg cellulitis', 'Type 2 diabetes']);

\echo '── claim search'
SELECT pg_temp.expect('full-text search finds the metformin plan in two notes',
  (SELECT array_agg(DISTINCT note_event_id::text ORDER BY note_event_id::text) FROM note_claims
    WHERE search @@ websearch_to_tsquery('english', 'hold metformin'))
  = ARRAY['evt_seed_consult', 'evt_seed_round']);

\echo '── write-once events and the notes status cascade'
DO $$
BEGIN
  BEGIN
    UPDATE timeline_events SET payload = payload || '{"review_status": "reviewed"}' WHERE id = 'evt_seed_lab_creatinine';
    RAISE EXCEPTION 'FAIL: a committed event was edited';
  EXCEPTION WHEN integrity_constraint_violation THEN NULL;     -- refused, as designed
  END;
END $$;
SELECT 'PASS  editing a committed event is refused';

BEGIN;
UPDATE timeline_events SET status = 'superseded' WHERE id = 'evt_seed_round';
SELECT pg_temp.expect('approved -> superseded is allowed and the note row follows',
  (SELECT event_status FROM notes WHERE event_id = 'evt_seed_round') = 'superseded');
SELECT pg_temp.expect('a superseded note removes its open plan action, so the hold rule clears',
  NOT EXISTS (SELECT 1 FROM rule_results WHERE rule_code = 'hold_vs_active_order'));
ROLLBACK;

BEGIN;
INSERT INTO timeline_events (tenant_id, id, patient_id, encounter_id, type, title, source, author_type, author_name, occurred_at)
VALUES ('demo_hospital', 'evt_verify_tmp', 'pat_ravi', 'enc_ipd_1', 'progress_note', 'tmp', 'verify', 'human', 'Verifier', now());
UPDATE timeline_events SET payload = '{"orders": []}' WHERE id = 'evt_verify_tmp';
SELECT 'PASS  the creating transaction may still fill in the payload';
ROLLBACK;

BEGIN;
SAVEPOINT s1;   -- SQLAlchemy begin_nested(), e.g. the MRN retry, inserts inside a savepoint
INSERT INTO timeline_events (tenant_id, id, patient_id, encounter_id, type, title, source, author_type, author_name, occurred_at)
VALUES ('demo_hospital', 'evt_verify_sp', 'pat_ravi', 'enc_ipd_1', 'progress_note', 'tmp', 'verify', 'human', 'Verifier', now());
RELEASE SAVEPOINT s1;
UPDATE timeline_events SET payload = '{"orders": []}' WHERE id = 'evt_verify_sp';
SELECT 'PASS  ... also when the event was inserted inside a savepoint';
ROLLBACK;

\echo '── demo reset: delete in seed._clear() order (documents before events, patients before findings)'
-- A document that an event points at, and a finding that points at the patient, make the order matter.
CREATE FUNCTION pg_temp.reset_rows() RETURNS void LANGUAGE sql AS $$
  INSERT INTO documents (tenant_id, id, patient_id, encounter_id, doc_type) VALUES ('demo_hospital', 'doc_verify', 'pat_ravi', 'enc_ipd_1', 'lab_report');
  INSERT INTO timeline_events (tenant_id, id, patient_id, encounter_id, type, title, source, author_type, author_name, occurred_at, document_id)
  VALUES ('demo_hospital', 'evt_verify_doc', 'pat_ravi', 'enc_ipd_1', 'document_review', 'tmp', 'verify', 'human', 'Verifier', now(), 'doc_verify');
  INSERT INTO findings (tenant_id, id, patient_id, rule_code, fact_a_table, fact_a_id, evidence_event_ids, dedupe_key, fingerprint)
  VALUES ('demo_hospital', 'fnd_verify', 'pat_ravi', 'unreviewed_abnormal', 'observation_facts', 'x', ARRAY['evt_seed_lab_creatinine'], 'verify', repeat('0', 40));
$$;
BEGIN;
SELECT pg_temp.reset_rows();
DELETE FROM documents; DELETE FROM drafts; DELETE FROM timeline_events; DELETE FROM encounters;
DELETE FROM patients; DELETE FROM findings;
SET CONSTRAINTS ALL IMMEDIATE;   -- force the deferred checks now instead of at commit
SELECT pg_temp.expect('reset order passes the deferred foreign keys, and facts go with their events',
  (SELECT count(*) FROM medication_facts) = 0 AND (SELECT count(*) FROM note_claims) = 0);
ROLLBACK;
DO $$
BEGIN
  PERFORM pg_temp.reset_rows();
  SET CONSTRAINTS ALL IMMEDIATE;
  DELETE FROM documents;           -- an event still points at it
  RAISE EXCEPTION 'FAIL: immediate checks accepted the reset order';
EXCEPTION WHEN foreign_key_violation THEN NULL;   -- rolled back to the block start, as intended
END $$;
SELECT 'PASS  ... while immediate checks would refuse it (why the keys are deferrable)';

\echo '── row-level security (as a normal application login, not the superuser)'
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mb_app') THEN CREATE ROLE mb_app NOLOGIN; END IF;
END $$;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO mb_app;
SET ROLE mb_app;
SET app.tenant_id = 'other_hospital';
SELECT pg_temp.expect('another tenant sees 0 events, 0 facts, 0 rule results',
  (SELECT count(*) FROM timeline_events) = 0 AND (SELECT count(*) FROM medication_facts) = 0
  AND (SELECT count(*) FROM rule_results) = 0);
RESET app.tenant_id;
SELECT pg_temp.expect('no tenant set sees nothing', (SELECT count(*) FROM patients) = 0);
SET app.tenant_id = 'demo_hospital';
SELECT pg_temp.expect('the owning tenant sees its rows', (SELECT count(*) FROM timeline_events) = 38);
RESET ROLE;

\echo 'ALL CHECKS PASSED'
