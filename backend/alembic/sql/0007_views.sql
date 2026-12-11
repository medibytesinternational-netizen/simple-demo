-- ─────────────────────────────────────────────────────────────── current state
-- The one definition of "current": the source event is approved (not superseded), and for
-- facts that replace each other, the newest fact for the same key wins.

-- One row per patient, assertion and substance. The same allergy is often recorded more than once
-- (registration, the allergy record, the F2 verification); the verified, then newest, one stands
-- for all, so a rule fires once per allergy, not once per mention.
CREATE VIEW current_allergies WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.assertion, coalesce(f.substance_concept_id, norm_key(f.substance_text))) f.*
FROM allergy_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved' AND f.verification <> 'refuted'
ORDER BY f.tenant_id, f.patient_id, f.assertion, coalesce(f.substance_concept_id, norm_key(f.substance_text)),
         f.verification = 'verified' DESC, f.effective_at DESC, f.id DESC;

CREATE VIEW current_consents WITH (security_invoker = true) AS
SELECT DISTINCT ON (f.tenant_id, f.patient_id, f.consent_type) f.*
FROM consent_facts f
JOIN timeline_events e ON (e.tenant_id, e.id) = (f.tenant_id, f.source_event_id)
WHERE e.status = 'approved'
ORDER BY f.tenant_id, f.patient_id, f.consent_type, f.effective_at DESC, f.id DESC;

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


-- Contradiction rules and discharge sections as plain SQL over the current_* views.
-- Run after schema.sql. Every view uses security_invoker, so row-level security applies.
-- Rules trust only facts that are structured (typed payload fields) or verified by a person.


-- ─────────────────────────────────────────────────────────────── contradiction rules
-- A recorded allergy and a "no known allergies" statement for the same patient.
CREATE VIEW rule_allergy_vs_nka WITH (security_invoker = true) AS
SELECT a.tenant_id, a.patient_id, coalesce(n.encounter_id, a.encounter_id) AS encounter_id, 'allergy_vs_nka' AS rule_code,
       'allergy_facts' AS fact_a_table, a.id AS fact_a_id, 'allergy_facts' AS fact_b_table, n.id AS fact_b_id,
       ARRAY[a.source_event_id, n.source_event_id] AS evidence_event_ids
FROM current_allergies a
JOIN current_allergies n ON (n.tenant_id, n.patient_id) = (a.tenant_id, a.patient_id)
WHERE a.assertion = 'affirmed' AND (a.provenance = 'structured' OR a.verification = 'verified')
  AND n.assertion = 'negated' AND n.substance_text IS NULL;

-- An active order for the allergen itself or for a drug in the allergen's class (any class, not only penicillin).
CREATE VIEW rule_allergy_vs_order WITH (security_invoker = true) AS
SELECT a.tenant_id, a.patient_id, o.encounter_id, 'allergy_vs_order' AS rule_code,
       'allergy_facts' AS fact_a_table, a.id AS fact_a_id, 'medication_facts' AS fact_b_table, o.id AS fact_b_id,
       ARRAY[a.source_event_id, o.source_event_id] AS evidence_event_ids
FROM current_allergies a
JOIN current_medication_orders o ON (o.tenant_id, o.patient_id) = (a.tenant_id, a.patient_id)
WHERE a.assertion = 'affirmed' AND o.status = 'active'
  AND (o.drug_concept_id = a.substance_concept_id
       OR EXISTS (SELECT 1 FROM concept_relations r
                  WHERE r.concept_id = o.drug_concept_id AND r.relation = 'member_of' AND r.target_concept_id = a.substance_concept_id));

-- An open plan to hold or stop a drug while its inpatient order is still active (any drug, not only metformin).
CREATE VIEW rule_hold_vs_active_order WITH (security_invoker = true) AS
SELECT p.tenant_id, p.patient_id, p.encounter_id, 'hold_vs_active_order' AS rule_code,
       'medication_facts' AS fact_a_table, p.id AS fact_a_id, 'medication_facts' AS fact_b_table, o.id AS fact_b_id,
       ARRAY[p.source_event_id, o.source_event_id] AS evidence_event_ids
FROM open_medication_plan_actions p
JOIN current_medication_orders o
  ON (o.tenant_id, o.patient_id, o.encounter_id) = (p.tenant_id, p.patient_id, p.encounter_id)
 AND (o.drug_concept_id = p.drug_concept_id OR o.drug_key = p.drug_key)
WHERE p.action IN ('hold', 'stop') AND p.assertion = 'affirmed'
  AND o.context = 'inpatient' AND o.status = 'active';

-- Two active inpatient orders whose drugs interact (each pair once).
CREATE VIEW rule_interaction WITH (security_invoker = true) AS
SELECT a.tenant_id, a.patient_id, a.encounter_id, 'interaction' AS rule_code,
       'medication_facts' AS fact_a_table, a.id AS fact_a_id, 'medication_facts' AS fact_b_table, b.id AS fact_b_id,
       ARRAY[a.source_event_id, b.source_event_id] AS evidence_event_ids
FROM current_medication_orders a
JOIN current_medication_orders b
  ON (b.tenant_id, b.patient_id, b.encounter_id, b.context) = (a.tenant_id, a.patient_id, a.encounter_id, a.context)
 AND a.drug_concept_id < b.drug_concept_id
JOIN concept_relations r
  ON (r.concept_id, r.relation, r.target_concept_id) = (a.drug_concept_id, 'interacts_with', b.drug_concept_id)
WHERE a.context = 'inpatient' AND a.status = 'active' AND b.status = 'active';

-- An active inpatient order whose renal limit is crossed by the latest result in the same visit.
CREATE VIEW rule_renal_limit WITH (security_invoker = true) AS
SELECT o.tenant_id, o.patient_id, o.encounter_id, 'renal_limit' AS rule_code,
       'medication_facts' AS fact_a_table, o.id AS fact_a_id, 'observation_facts' AS fact_b_table, l.id AS fact_b_id,
       ARRAY[o.source_event_id, l.source_event_id] AS evidence_event_ids
FROM current_medication_orders o
JOIN concept_relations r ON (r.concept_id, r.relation) = (o.drug_concept_id, 'renal_limit')
JOIN latest_observations l
  ON (l.tenant_id, l.patient_id, l.encounter_id) = (o.tenant_id, o.patient_id, o.encounter_id)
 AND l.code_concept_id = r.target_concept_id
WHERE o.context = 'inpatient' AND o.status = 'active'
  AND l.value_num < (r.detail ->> 'below')::numeric;

-- The latest result is abnormal and has not been reviewed.
CREATE VIEW rule_unreviewed_abnormal WITH (security_invoker = true) AS
SELECT l.tenant_id, l.patient_id, l.encounter_id, 'unreviewed_abnormal' AS rule_code,
       'observation_facts' AS fact_a_table, l.id AS fact_a_id, NULL AS fact_b_table, NULL AS fact_b_id,
       ARRAY[l.source_event_id] AS evidence_event_ids
FROM latest_observations l
WHERE l.category = 'lab' AND l.review_status = 'unreviewed' AND l.flag NOT IN ('normal', 'unknown');

-- All rules in one shape; the findings writer upserts these by dedupe_key.
CREATE VIEW rule_results WITH (security_invoker = true) AS
          SELECT * FROM rule_allergy_vs_nka
UNION ALL SELECT * FROM rule_allergy_vs_order
UNION ALL SELECT * FROM rule_hold_vs_active_order
UNION ALL SELECT * FROM rule_interaction
UNION ALL SELECT * FROM rule_renal_limit
UNION ALL SELECT * FROM rule_unreviewed_abnormal;

-- ─────────────────────────────────────────────────────────────── discharge sections
CREATE VIEW discharge_diagnoses WITH (security_invoker = true) AS
SELECT DISTINCT ON (c.tenant_id, c.patient_id, c.encounter_id, norm_key(c.condition_text))
       c.tenant_id, c.patient_id, c.encounter_id, c.condition_text, c.role, c.source_event_id
FROM condition_facts c
JOIN timeline_events e ON (e.tenant_id, e.id) = (c.tenant_id, c.source_event_id)
WHERE e.status = 'approved' AND c.assertion = 'affirmed' AND c.role IN ('provisional', 'admission', 'discharge')
ORDER BY c.tenant_id, c.patient_id, c.encounter_id, norm_key(c.condition_text),
         array_position(ARRAY['discharge', 'admission', 'provisional'], c.role::text);

-- Medicines at discharge compared with what the patient took at home.
-- One grouped pass instead of a FULL JOIN: a patient filter on the grouping columns is pushed down
-- into the index, so the view stays per-patient fast on a large table (see the scale check).
CREATE VIEW discharge_medication_changes WITH (security_invoker = true) AS
WITH m AS (
  SELECT tenant_id, patient_id, encounter_id, drug_key,
         max(drug_text)       FILTER (WHERE context = 'inpatient') AS i_drug,
         max(drug_text)       FILTER (WHERE context = 'home')      AS h_drug,
         max(status)          FILTER (WHERE context = 'inpatient') AS i_status,
         max(dose)            FILTER (WHERE context = 'inpatient') AS i_dose,
         max(dose)            FILTER (WHERE context = 'home')      AS h_dose,
         max(route)           FILTER (WHERE context = 'inpatient') AS i_route,
         max(route)           FILTER (WHERE context = 'home')      AS h_route,
         max(frequency)       FILTER (WHERE context = 'inpatient') AS i_frequency,
         max(frequency)       FILTER (WHERE context = 'home')      AS h_frequency,
         max(source_event_id) FILTER (WHERE context = 'inpatient') AS i_event,
         max(source_event_id) FILTER (WHERE context = 'home')      AS h_event
  FROM current_medication_orders
  WHERE context = 'inpatient' OR (context = 'home' AND status <> 'stopped')
  GROUP BY tenant_id, patient_id, encounter_id, drug_key
)
SELECT tenant_id, patient_id, encounter_id, coalesce(i_drug, h_drug) AS drug,
       CASE
         WHEN h_drug IS NULL AND i_status = 'stopped' THEN 'started_and_stopped'
         WHEN h_drug IS NULL THEN 'new'
         WHEN i_drug IS NULL THEN 'not_continued'
         WHEN i_status = 'stopped' THEN 'stopped'
         WHEN i_status = 'on_hold' THEN 'on_hold'
         WHEN (i_dose, i_route, i_frequency) IS DISTINCT FROM (h_dose, h_route, h_frequency) THEN 'changed'
         ELSE 'continued'
       END AS change,
       h_dose AS home_dose, i_dose AS current_dose, i_route AS route, i_frequency AS frequency,
       array_remove(ARRAY[h_event, i_event], NULL) AS evidence_event_ids
FROM m;

-- Requests still waiting. The workflow tables are the authority for whether a request is open:
-- exporting an investigation or matching a record changes the row and writes no event, so
-- order_facts (what a note ordered) cannot tell. A draft request is not yet an order.
CREATE VIEW open_requests WITH (security_invoker = true) AS
SELECT tenant_id, patient_id, encounter_id, 'investigation' AS kind, study AS item, status, source_event_id, id AS request_id
FROM investigation_requests WHERE status IN ('requested', 'approved', 'exported')
UNION ALL
SELECT tenant_id, patient_id, encounter_id, 'referral', specialty, status, consult_event_id, id
FROM referrals WHERE status IN ('queued', 'sent', 'acknowledged')
UNION ALL
SELECT tenant_id, patient_id, encounter_id, 'record_request', r.record,
       CASE WHEN status = 'overdue' OR due_at < now() THEN 'overdue' ELSE status END, NULL, id
FROM document_requests, jsonb_array_elements_text(records_requested) AS r(record)
WHERE status IN ('approved', 'sent', 'overdue', 'exported');

-- Everything still waiting at discharge: unreviewed results and open requests.
CREATE VIEW discharge_pending WITH (security_invoker = true) AS
SELECT tenant_id, patient_id, encounter_id, 'unreviewed_result' AS kind, label AS item, flag AS detail, source_event_id
FROM latest_observations WHERE category = 'lab' AND review_status = 'unreviewed'
UNION ALL
SELECT tenant_id, patient_id, encounter_id, 'open_' || kind, item, status, source_event_id
FROM open_requests;
