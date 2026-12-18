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

-- Whether the schema accepts a statement. The statement is always undone.
CREATE FUNCTION pg_temp.accepts(stmt text) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE ran boolean := false;
BEGIN
  BEGIN
    EXECUTE stmt;
    ran := true;
    RAISE EXCEPTION 'undo';
  EXCEPTION WHEN OTHERS THEN RETURN ran;
  END;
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
SELECT pg_temp.expect('pending also lists the open ultrasound, the sent referral and the overdue pre-auth letter (F9 misses all three)',
  (SELECT array_agg(kind || ':' || item || ':' || detail ORDER BY kind) FROM discharge_pending WHERE encounter_id = 'enc_ipd_1')
  = ARRAY['open_investigation:Renal ultrasound with Doppler:approved', 'open_record_request:Pre-authorization approval letter:overdue',
          'open_referral:Nephrology:sent', 'unreviewed_result:Creatinine:high']);
SELECT pg_temp.expect('a request stops being pending when its workflow row closes, with no event needed',
  (SELECT count(*) FROM discharge_pending WHERE encounter_id = 'enc_ipd_1' AND kind LIKE 'open_%') = 3);
BEGIN;
UPDATE referrals SET status = 'completed', completed_at = now() WHERE id = 'ref_seed_neph';
UPDATE document_requests SET status = 'matched' WHERE id = 'req_seed_preauth';
SELECT pg_temp.expect('... completed referral and matched record drop out',
  (SELECT array_agg(item) FROM discharge_pending WHERE encounter_id = 'enc_ipd_1' AND kind LIKE 'open_%')
  = ARRAY['Renal ultrasound with Doppler']);
ROLLBACK;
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

\echo '── demo reset: delete in seed._clear() order (documents before events, patients before the extension tables)'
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
-- seed._clear() order: the core tables, then the RESETTABLE extension tables (after patients).
DELETE FROM audit_entries; DELETE FROM llm_calls; DELETE FROM claim_reviews; DELETE FROM bill_line_items;
DELETE FROM investigation_requests; DELETE FROM referrals; DELETE FROM document_requests; DELETE FROM documents;
DELETE FROM alerts; DELETE FROM tasks; DELETE FROM drafts; DELETE FROM timeline_events; DELETE FROM encounters;
DELETE FROM patients; DELETE FROM f06_reconciliation_decisions; DELETE FROM integration_syncs;
DELETE FROM outbound_messages; DELETE FROM transcription_jobs; DELETE FROM findings;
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
SELECT pg_temp.expect('another tenant sees none of the hospitals in tenants', (SELECT count(*) FROM tenants) = 0);
RESET app.tenant_id;
SELECT pg_temp.expect('no tenant set sees nothing', (SELECT count(*) FROM patients) = 0 AND (SELECT count(*) FROM tenants) = 0);
SET app.tenant_id = 'demo_hospital';
SELECT pg_temp.expect('the owning tenant sees all its rows (37 seeded events + 1 migrated patient-list event)',
  (SELECT count(*) FROM timeline_events) = 38 AND (SELECT count(*) FROM tasks) = 4 AND (SELECT count(*) FROM tariff_items) = 11);
SELECT pg_temp.expect('...and sees only its own row in tenants', (SELECT count(*) FROM tenants) = 1 AND (SELECT id FROM tenants) = 'demo_hospital');
RESET ROLE;
SELECT pg_temp.expect('row-level security is enabled and forced on every table that has tenant_id, and on tenants',
  NOT EXISTS (SELECT 1 FROM information_schema.columns c JOIN pg_class k ON k.relname = c.table_name AND k.relkind = 'r'
              WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id'
                AND NOT (k.relrowsecurity AND k.relforcerowsecurity))
  AND (SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE relname = 'tenants' AND relkind = 'r'));

\echo '── operational tables'
DO $$
BEGIN
  UPDATE tenants SET environment = 'production' WHERE id = 'demo_hospital';
  BEGIN
    DELETE FROM audit_entries WHERE tenant_id = 'demo_hospital';
    RAISE EXCEPTION 'FAIL: production audit entries were deleted';
  EXCEPTION WHEN integrity_constraint_violation THEN NULL;   -- refused, as designed
  END;
  RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'rollback';
EXCEPTION WHEN raise_exception THEN
  IF SQLERRM <> 'rollback' THEN RAISE; END IF;                -- undo the environment change
END $$;
SELECT 'PASS  audit entries are append-only in a production tenant, deletable in a demo tenant';
-- Phase 5: UPDATE and TRUNCATE are refused always; DELETE only when the tenant is explicitly demo.
DO $$
BEGIN
  BEGIN
    UPDATE audit_entries SET actor_name = 'changed' WHERE tenant_id = 'demo_hospital';
    RAISE EXCEPTION 'FAIL: an audit entry was updated';
  EXCEPTION WHEN integrity_constraint_violation THEN NULL;
  END;
  BEGIN
    TRUNCATE audit_entries;
    RAISE EXCEPTION 'FAIL: audit entries were truncated';
  EXCEPTION WHEN integrity_constraint_violation THEN NULL;
  END;
END $$;
SELECT 'PASS  audit entries cannot be updated or truncated, even in a demo tenant';
DO $$
DECLARE c text;
BEGIN
  ALTER TABLE tenants ALTER COLUMN environment DROP NOT NULL;
  FOR c IN SELECT conname FROM pg_constraint WHERE conrelid = 'tenants'::regclass AND contype = 'c' LOOP
    EXECUTE format('ALTER TABLE tenants DROP CONSTRAINT %I', c);
  END LOOP;
  UPDATE tenants SET environment = NULL WHERE id = 'demo_hospital';
  BEGIN
    DELETE FROM audit_entries WHERE tenant_id = 'demo_hospital';
    RAISE EXCEPTION 'FAIL: audit entries were deleted with no environment on the tenant';
  EXCEPTION WHEN integrity_constraint_violation THEN NULL;   -- refused: no environment fails closed
  END;
  RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'rollback';
EXCEPTION WHEN raise_exception THEN
  IF SQLERRM <> 'rollback' THEN RAISE; END IF;
END $$;
SELECT 'PASS  audit entries cannot be deleted when the tenant has no explicit demo environment';
SELECT pg_temp.expect('the audit hash-chain columns and the sequence index exist',
  (SELECT count(*) FROM information_schema.columns WHERE table_name = 'audit_entries' AND column_name IN ('seq', 'prev_hash', 'row_hash')) = 3
  AND EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'ux_audit_seq'));
SELECT pg_temp.expect('the demo tenant is still demo after that check', (SELECT environment FROM tenants WHERE id = 'demo_hospital') = 'demo');
SELECT pg_temp.expect('an audio capture without consent is refused',
  NOT pg_temp.accepts($q$INSERT INTO intake_captures (tenant_id, id, kind) VALUES ('demo_hospital', 'itk_0123456789ab', 'audio')$q$));
SELECT pg_temp.expect('a transcription job needs a patient or an intake capture',
  NOT pg_temp.accepts($q$INSERT INTO transcription_jobs (tenant_id, audio_id, upload_filename, content_type, submitted_by)
                         VALUES ('demo_hospital', 'aud_x', 'a.webm', 'audio/webm', 'x')$q$));
SELECT pg_temp.expect('a stored file path must be relative',
  NOT pg_temp.accepts($q$INSERT INTO documents (tenant_id, id, patient_id, doc_type, path)
                         VALUES ('demo_hospital', 'doc_abs', 'pat_ravi', 'lab_report', '/etc/passwd')$q$)
  AND NOT pg_temp.accepts($q$INSERT INTO documents (tenant_id, id, patient_id, doc_type, path)
                             VALUES ('demo_hospital', 'doc_up', 'pat_ravi', 'lab_report', 'notes/../../x')$q$));

\echo 'ALL CHECKS PASSED'
