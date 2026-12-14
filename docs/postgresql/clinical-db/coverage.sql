-- Coverage check: everything the backend test suite writes, across every feature, loads into this
-- schema and turns into the rows the design promises. One tenant per test.
--   1. from backend/: PYTHONPATH=../docs/postgresql/clinical-db/tools pytest -p capture_plugin   (writes final.json, each test's final database)
--   2. python tools/project.py --capture final.json > load_capture.sql
--   3. psql -f schema.sql -f queries.sql -f load_capture.sql   (count the ERROR lines: expected 0)
--   4. psql -v tests=<number of tests> -f coverage.sql          (as the owner, which sees every tenant)
\set ON_ERROR_STOP on

CREATE FUNCTION pg_temp.expect(label text, ok boolean) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
  IF NOT ok THEN RAISE EXCEPTION 'FAIL: %', label; END IF;
  RETURN 'PASS  ' || label;
END $$;

CREATE TEMP VIEW fact_sources AS
          SELECT tenant_id, source_event_id FROM allergy_facts
UNION ALL SELECT tenant_id, source_event_id FROM medication_facts
UNION ALL SELECT tenant_id, source_event_id FROM condition_facts
UNION ALL SELECT tenant_id, source_event_id FROM observation_facts
UNION ALL SELECT tenant_id, source_event_id FROM procedure_facts
UNION ALL SELECT tenant_id, source_event_id FROM order_facts
UNION ALL SELECT tenant_id, source_event_id FROM instruction_facts
UNION ALL SELECT tenant_id, source_event_id FROM consent_facts;

-- The typed field each fact-producing event type is read from. An event without it stays in the
-- record with no facts (the projector reports it), so it is not counted as a miss.
CREATE TEMP TABLE handled (type text PRIMARY KEY, field text);
INSERT INTO handled VALUES
  ('allergy_record', 'substance'), ('med_order', 'drug'), ('lab_result', 'name'), ('device_reading', 'label'),
  ('procedure', NULL), ('medication_administration', 'drug'), ('reconciliation_decision', 'drug'), ('consent', NULL),
  ('nursing_chart', 'entries'), ('document_request', 'records'), ('investigation_request', 'study'), ('referral', NULL),
  ('vitals', NULL), ('patient_lists_import', NULL);

\echo '── events by type: how many, and how many produced no fact although their typed field is there'
SELECT e.type, count(*) AS events,
       count(*) FILTER (WHERE h.type IS NOT NULL AND (h.field IS NULL OR e.payload ? h.field)
                          AND NOT EXISTS (SELECT 1 FROM fact_sources f WHERE (f.tenant_id, f.source_event_id) = (e.tenant_id, e.id))) AS misses,
       count(n.event_id) AS note_rows
FROM timeline_events e
LEFT JOIN handled h ON h.type = e.type
LEFT JOIN notes n ON (n.tenant_id, n.event_id) = (e.tenant_id, e.id)
GROUP BY e.type ORDER BY e.type;

SELECT pg_temp.expect('every test loaded as its own tenant', (SELECT count(*) FROM tenants) = :tests);
SELECT pg_temp.expect('every event of a fact-producing type with its typed field produced at least one fact',
  NOT EXISTS (SELECT 1 FROM timeline_events e JOIN handled h ON h.type = e.type
              WHERE (h.field IS NULL OR e.payload ? h.field)
                AND NOT EXISTS (SELECT 1 FROM fact_sources f WHERE (f.tenant_id, f.source_event_id) = (e.tenant_id, e.id))
                AND NOT (e.type = 'vitals' AND NOT e.payload ?| ARRAY['temperature_c', 'heart_rate', 'systolic', 'diastolic', 'respiratory_rate', 'spo2'])));
SELECT pg_temp.expect('every signed note of a note type has its notes row',
  NOT EXISTS (SELECT 1 FROM timeline_events e
              WHERE e.type IN ('consult_note', 'admission_note', 'round_note', 'progress_note', 'nurse_progress_note', 'nursing_note',
                               'reconciliation', 'icu_flow_sheet', 'discharge_summary', 'investigation_request', 'referral',
                               'claim_review', 'revenue_review', 'referral_consult', 'document_review', 'note')
                AND NOT EXISTS (SELECT 1 FROM notes n WHERE (n.tenant_id, n.event_id) = (e.tenant_id, e.id))));

\echo '── the fact kinds added for the whole product'
SELECT pg_temp.expect('F6 medicine doses given / held / refused  -> medication_facts administration',
  (SELECT count(DISTINCT status) FROM medication_facts WHERE fact_kind = 'administration') = 3);
SELECT pg_temp.expect('F6 reconciliation decisions               -> medication_facts decision',
  EXISTS (SELECT 1 FROM medication_facts WHERE fact_kind = 'decision'));
SELECT pg_temp.expect('F9 signed discharge medicine list          -> medication_facts context discharge',
  EXISTS (SELECT 1 FROM medication_facts WHERE context = 'discharge'));
SELECT pg_temp.expect('F3 nursing chart instructions              -> instruction_facts nursing',
  EXISTS (SELECT 1 FROM instruction_facts WHERE kind = 'nursing'));
SELECT pg_temp.expect('F4 investigations ordered in a note        -> order_facts investigation',
  EXISTS (SELECT 1 FROM order_facts o JOIN timeline_events e ON (e.tenant_id, e.id) = (o.tenant_id, o.source_event_id)
          WHERE e.type = 'progress_note' AND o.order_kind = 'investigation'));
SELECT pg_temp.expect('F11 referrals                              -> order_facts referral',
  EXISTS (SELECT 1 FROM order_facts WHERE order_kind = 'referral'));
SELECT pg_temp.expect('registration allergies and "no known allergies" -> allergy_facts',
  EXISTS (SELECT 1 FROM allergy_facts a JOIN timeline_events e ON (e.tenant_id, e.id) = (a.tenant_id, a.source_event_id)
          WHERE e.type = 'registration' AND a.assertion = 'affirmed')
  AND EXISTS (SELECT 1 FROM allergy_facts a JOIN timeline_events e ON (e.tenant_id, e.id) = (a.tenant_id, a.source_event_id)
              WHERE e.type = 'registration' AND a.assertion = 'negated'));
SELECT pg_temp.expect('patient problem lists                      -> condition_facts problem_list',
  EXISTS (SELECT 1 FROM condition_facts WHERE role = 'problem_list'));
SELECT pg_temp.expect('recording consent                          -> consent_facts, current_consents',
  EXISTS (SELECT 1 FROM current_consents WHERE consent_type = 'consultation_capture'));
SELECT pg_temp.expect('F8 radiology and outside discharge summaries -> notes with one claim per field read',
  NOT EXISTS (SELECT 1 FROM notes n WHERE n.note_type = 'document_review'
              AND NOT EXISTS (SELECT 1 FROM note_claims c WHERE (c.tenant_id, c.note_event_id) = (n.tenant_id, n.event_id))));
-- Recording before registration (POST /intake/audio) was removed with the role-permissions split, so
-- the tests no longer write an intake-owned job; schema.sql still allows one (patient or intake capture).
SELECT pg_temp.expect('no transcription job is stored against a fake intake:<id> patient id',
  NOT EXISTS (SELECT 1 FROM transcription_jobs WHERE patient_id LIKE 'intake:%'));

\echo '── every rule and discharge view runs over all tenants'
SELECT (SELECT count(*) FROM rule_results) AS rule_rows, (SELECT count(*) FROM discharge_pending) AS pending,
       (SELECT count(*) FROM discharge_medication_changes) AS med_changes, (SELECT count(*) FROM discharge_diagnoses) AS diagnoses,
       (SELECT count(*) FROM open_requests) AS open_requests;
SELECT pg_temp.expect('no rule fires twice for the same allergy mentioned in several places',
  NOT EXISTS (SELECT 1 FROM rule_results r JOIN allergy_facts a ON (a.tenant_id, a.id) = (r.tenant_id, r.fact_a_id)
              WHERE r.rule_code IN ('allergy_vs_order', 'allergy_vs_nka')
              GROUP BY r.tenant_id, r.patient_id, r.rule_code, r.fact_b_id, coalesce(a.substance_concept_id, norm_key(a.substance_text))
              HAVING count(*) > 1));

\echo 'ALL COVERAGE CHECKS PASSED'
