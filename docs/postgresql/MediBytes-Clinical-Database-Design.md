# MediBytes Database Design: the whole product, from registration to discharge

**Document type:** reviewed design. Decisions C1–C13 were approved for implementation on 2026-12-08.
**Scope:** every feature (registration and intake, F1–F16, S17) and every piece of data it stores. Each clinical note is also stored as structured facts, so the discharge summary and contradiction checks become queries.
**What has been run:** on a throw-away PostgreSQL 18.7 database, the schema, the queries and the checks in [`clinical-db/`](clinical-db/) were run in three ways:
- against today's code on the seeded patient;
- against everything the backend test suite writes (section 14);
- against 20,000 cloned patients.

**Relation to the earlier design:** this is a new design, not an edit of [`MediBytes-OPD-PostgreSQL-Design-REVISED.md`](MediBytes-OPD-PostgreSQL-Design-REVISED.md) (commit 434116c). That document is left unchanged. Its checked findings are carried over and credited in section 13.

| File | What it is |
|---|---|
| [`clinical-db/schema.sql`](clinical-db/schema.sql) | All 39 tables (34 tenant tables, 5 reference tables), keys, triggers, `current_*` views and row-level security |
| [`clinical-db/queries.sql`](clinical-db/queries.sql) | The six contradiction rules, open requests and the discharge sections as SQL views |
| [`clinical-db/verify.sql`](clinical-db/verify.sql) | 32 pass/fail checks against today's code on the seeded patient, plus the write-once, reset, security and storage rules |
| [`clinical-db/coverage.sql`](clinical-db/coverage.sql) | Checks that every feature's data, as the test suite writes it, loads and becomes the promised rows |
| [`clinical-db/scale_check.sql`](clinical-db/scale_check.sql) | Clones the seeded patient 20,000 times and times the per-patient queries |
| [`clinical-db/tools/`](clinical-db/tools/) | `project.py`, the reference projector. `coverage.py` checks that every event type in the code is in its registry. `oracle.py` records today's output for the seeded patient. `capture_plugin.py` records what each test wrote |

---

## 1. Summary

Today every clinical note is one JSON `payload` on `timeline_events`, kept in SQLite. Two important jobs read those payloads in Python: the discharge summary and contradiction checking. This causes four problems:
- **Contradictions are found by matching text.** For example, the regex "no known allergies" (`services/claims.py:14`) and `stop|hold <drug>` (`claims.py:23`, `rules.py:328`). Two rules only work for one drug: R6 is hard-coded to metformin and R2 to penicillin.
- **"Current" means something different in each reader.** Some readers filter superseded notes in Python, some in SQL, and `get_state()` does not filter them at all. A held drug is spelled `on_hold`, `held` or `discontinued`, depending on the writer.
- **Allergies are kept in three places.** They are strings on `patients.allergies`, `allergy_record` events, and draft `allergies_to_verify`.
- **It does not scale.** Every filter runs in Python over `list_events(limit=1000)`. F9 keeps only the 120 newest events, so on a long stay the admission diagnosis can drop out. `/dashboard` makes 4 full scans plus one loop per patient. `timeline_events` has no index on type, status or time.

**This design covers the whole product.** There are four layers:
- **Record:** the event stays the record of what happened.
- **Notes:** every note is also stored as rows, one per note and one per claim.
- **Facts:** every clinical fact becomes a typed row: an allergy, medicine, diagnosis, result, procedure, order, instruction or consent. Facts are derived from the events and can be rebuilt at any time.
- **Workflow:** the operational tables (tasks, requests, referrals, billing, transcription, integration, credits, audit) keep the live state of each workflow.

Contradiction rules and discharge sections become SQL views. Every table that belongs to a hospital carries `tenant_id` from day one, so the same schema runs one hospital now and many later without changing a key. Section 4 maps each feature, from the front desk to discharge and the claim, to its tables.

**Results:**
- **Seeded patient:**
  - All 32 checks pass.
  - The six rules find today's contradictions and alerts R1–R6, citing the same evidence events. One rule also cites the allergy record.
  - Current medicines match `get_state()`.
  - The discharge pending list finds four items. Today's F9 finds one; it misses the open renal ultrasound, the sent nephrology referral and the overdue pre-authorisation letter.
- **Every feature:** the data from 750 of the 753 backend tests loads completely, one hospital per test. The other 3 are rightly refused: they plant rows for a patient that does not exist. All 36 event types the code can write are handled. Section 14.1 has the details.
- **At scale:** with 20,000 patients (760k events, 1.0M facts), each per-patient query takes 1–61 ms (section 14.2).

**The rules match today's code on the seed because the seed records the metformin hold as a structured plan action.** On real notes a plan is often written only as text. The hold rule then needs the extraction step (decision C2), and the Python phrase matcher stays until it exists (section 12).

## 2. Goals and non-goals

**Goals**
1. Give every piece of data the product stores a defined home: clinical record, notes, facts, workflow state, billing, platform.
2. Store every clinical note as structured rows that are easy to retrieve.
3. Build the discharge summary by query for one visit, with nothing silently cut off.
4. Detect contradictions by query, for any drug or allergen, using typed facts instead of phrases.
5. Use one definition of "current" and one normalisation of names.
6. Scale in two phases, one hospital now and many hospitals later, without changing keys.

**Non-goals**
- An AI extractor that turns free-text claims into facts. The schema has a place for extracted facts (`provenance = 'extracted'`, linked to their claim). Building the extractor and its confirmation screen is separate work (decision C2).
- Clinical coding (SNOMED CT, RxNorm, LOINC). Concepts have optional code columns, filled in later (decision C5).
- Moving stored files into the database. Uploaded scans, generated note pages and intake recordings stay in file storage. The database keeps each file's relative path, hash and size (section 13).

## 3. The layer model

```mermaid
erDiagram
    tenants ||--o{ patients : owns
    patients ||--o{ encounters : has
    encounters ||--o{ timeline_events : records
    timeline_events ||--o| notes : "is a note"
    notes ||--o{ note_claims : "made of"
    timeline_events ||--o{ FACTS : "projected into"
    note_claims ||--o{ FACTS : "extracted into"
    concepts ||--o{ FACTS : names
    FACTS ||--o{ findings : "rules find"
    encounters ||--o{ WORKFLOW : "work for the visit"
    FACTS {
        table allergy_facts
        table medication_facts
        table condition_facts
        table observation_facts
        table procedure_facts
        table order_facts
        table instruction_facts
        table consent_facts
    }
    WORKFLOW {
        table tasks
        table investigation_requests
        table referrals
        table document_requests
        table bill_line_items
        table claim_reviews
    }
```

| Layer | Tables | Who writes it | Can it change? |
|---|---|---|---|
| **Record** | `timeline_events`, `documents` | The existing writers, unchanged | Events are write-once (section 5.3) |
| **Notes** | `notes` (one row per signed note of any type), `note_claims` (one row per claim) | The projector, from the note event | Rebuilt from the event |
| **Facts** | 8 typed fact tables | The projector, from typed payload fields. Free-text claims become facts only through a versioned extractor whose output a person confirms | Rebuilt from the events |
| **Findings** | `findings`, `contradiction_rules` | The findings writer, from the rule views | Status: open / resolved / dismissed |
| **Workflow** | tasks, requests, referrals, reconciliation decisions, billing, claims, alerts | The feature code, as today | Yes: these hold the live state of each workflow |
| **Platform** | intake captures, transcription jobs, model calls, credits, audit, integration | The feature code, as today | Audit is append-only in production |

**A claim is the unit every note is built from today:** `{text, source_event_ids, source_segment_ids, confidence, human_authored, origin}`. `note_claims` stores claims as they are, so every existing note can be stored this way at once, and every claim can be searched by full text. The projector finds claims in any note format by walking the payload. Section 11 lists the keys it skips.

**Which layer answers which question.** A workflow table is the authority for its workflow's state. For example, "is this referral still open?" is answered by `referrals.status`. Exporting an investigation or matching a record changes that row and writes no event. The fact layer records what was ordered, said and done, with its source, and is the authority for clinical questions. Section 9 shows how the discharge pending list reads both.

## 4. Feature coverage: from patient in to patient out

Every feature, in the order a patient meets it, with what it stores and where.

| Stage / feature | What it stores | Tables (facts derived by the projector in *italics*) |
|---|---|---|
| **Front desk intake** | A document or recording taken before the patient is registered; consent for audio | `intake_captures` (today a `meta.json` file per capture, `services/intake.py`), `transcription_jobs` |
| **Registration** | Demographics, MRN, OPD visit, allergies, "no known allergies", problems | `patients`, `encounters`, `registration` event → *`allergy_facts`*, *`condition_facts` role `problem_list`* |
| **Consent** | Consent type, granted or refused, by whom | `consent` event → *`consent_facts`*, view `current_consents` |
| **Transcription** | Audio job, delivery state, segments, generated draft | `transcription_jobs`, `transcript` event (kept as the record; claims cite its segment ids), `drafts`, `llm_calls`, `credit_ledger` |
| **F1 Consultation** | The OPD note | `consult_note` event → `notes`, `note_claims`, *conditions* (complaints, provisional, past), *follow-up instructions*, *negated allergy* for "no known allergies"; the signed page → `documents` |
| **F2 Admission** | Admission assessment and the move to IPD | `admission_note` → notes, claims, *conditions*, *verified allergies* from `allergies_to_verify`; `admission` event and `encounters` (the new IPD visit) |
| **F3 Ward round** | Round note, plan actions, proposed tasks, nursing instructions | `round_note` → notes, claims, *`medication_facts` plan actions*; `tasks`; `nursing_chart` event → *`instruction_facts` kind `nursing`* |
| **F4 Progress notes** | Doctor and nurse notes; investigations ordered in the text | `progress_note`, `nurse_progress_note` → notes, claims, *`order_facts`*; `investigation_requests`; printed progress report → `documents` |
| **Medicines** | Orders (home and inpatient), doses given, held or refused | `med_order` → *`medication_facts` order*; `medication_administration` → *administration* |
| **Results and vitals** | Labs, vitals, bedside device readings | `lab_result`, `vitals`, `device_reading` → *`observation_facts`*; a review becomes a `result_review` event (decision C6) |
| **F5 Alerts** | Rule alerts R1–R6 and how each was handled | `alerts` today; `findings` from the rule views (decision C1) |
| **F6 Reconciliation** | Home-vs-hospital differences and the clinician's decision on each | `f06_reconciliation_decisions`; `reconciliation_decision` event → *`medication_facts` decision*; signed review → notes |
| **F7 ICU flow sheet** | Ventilator, infusions, intake-output, neuro, lines, skin, ward chart | `device_reading` → *`observation_facts`* by category; the signed sheet → notes (its summary only, so readings are not stored twice) |
| **F8 Documents** | Uploaded scans, OCR text, fields read, confirmation | `documents` (file, `ocr_status`, `raw_text`, `extracted`); lab reports → `lab_result` events → *observations*; radiology and outside discharge summaries → `document_review` → notes, one claim per field |
| **Record requests** | Records asked for (for example pre-authorisation), due date, matched document | `document_requests`; `document_request` event → *`order_facts`* |
| **F10 Investigations** | Request, priority, status, export | `investigation_requests` (status authority); `investigation_request` note → *`order_facts`*; `outbound_messages` (FHIR ServiceRequest) |
| **F11 Referrals** | Question, urgency, status, the specialist's answer | `referrals` (status authority); `referral` note → *`order_facts` referral*; `referral_consult` → a note with the answer; `referral_update` kept as the record |
| **F15 Tasks** | Ward tasks: role, queue, acknowledgement, escalation, completion | `tasks`; `task_completed` kept as the record |
| **F16 Timeline** | Everything, in order | `timeline_events`, indexed by patient, visit, type, status and time |
| **F9 Discharge** | Summary, medicines at discharge, follow-up, red flags, pending items | `discharge_summary` → notes, claims, *`medication_facts` context `discharge`*, *instructions*; views `discharge_*` (section 9); printed form → `documents`; `encounters.discharged_at` |
| **F12 Claim pack** | Review gaps, status | `claim_reviews`, `claim_review` note, `bill_line_items`, `document_requests` |
| **F13 Revenue leakage** | Unbilled, underbilled and unsupported items | `tariff_items` (per hospital), `bill_line_items`, *`procedure_facts` billing code*, `revenue_review` note |
| **F14 Dashboard** | Ward overview | Reads `encounters`, `findings` / `alerts`, `tasks`, `open_requests` (a read replica in phase 2) |
| **S17 Integration** | Inbound bundles and pulls; outbound FHIR | `integration_syncs`, `outbound_messages` (payload kept as `json`, byte-exact); FHIR-ingested events become facts like any other |
| **Platform** | Staff, model calls, credits, audit | `users` (today a list in `services/identity.py`), `llm_calls`, `credit_account`, `credit_ledger`, `audit_entries` (append-only in production) |

## 5. Conventions

### 5.1 Keys and tenants
- **Every table that belongs to a hospital has `tenant_id`.** That is 34 tables. The primary key starts with `tenant_id`, and every foreign key includes it.
  - A row can therefore never point at another hospital's row.
  - PostgreSQL requires the partition key in every primary key and unique constraint. Including `tenant_id` now means the tables can be hash-partitioned on it later without changing a key. This is the change that is expensive to add afterwards.
- **Composite foreign keys also include `patient_id`,** for example `(tenant_id, source_event_id, patient_id)`. A fact can only point at an event of the same patient.
- **All 74 foreign keys between hospital tables are `DEFERRABLE INITIALLY DEFERRED`,** as in 434116c, so they are checked at commit. The demo reset (`seed._clear()`) deletes in an order that immediate checks refuse. The verification runs that exact order (section 14). The 20 foreign keys to reference tables check immediately; the reset never deletes those tables.
- **Existing text ids are kept** (`pat_…`, `enc_…`, `evt_…`), because URLs, stored file names and the frontend depend on them. This is carried over from 434116c.
- **Five tables are shared reference data with no `tenant_id`:** `tenants`, `concepts`, `concept_aliases`, `concept_relations` and `contradiction_rules`. Each hospital's prices, `tariff_items`, belong to that hospital.

### 5.2 Types
| Item | Rule |
|---|---|
| Times | `timestamptz`. Each hospital's display time zone is stored in `tenants.timezone`. Existing values are naive IST and are converted as IST (decision C4). |
| Money | `numeric(12,2)` for bill amounts and tariff prices. Today they are floats, which can make sums inexact. |
| JSON | `jsonb`, so payloads can be queried and indexed. Only `outbound_messages.payload` stays `json`, because those exact bytes are sent to other systems. |
| Status words | One vocabulary per column, enforced by CHECK. The lists come from the code and were checked against every row the test suite writes. Old spellings are mapped once, by the projector: `held` → `on_hold`, `discontinued` → `stopped`. Visit kinds `Daycare` and `inpatient` become `DAYCARE` and `IPD` (decision C10). |
| Names | One SQL function, `norm_key(text)`: trims, lower-cases, collapses spaces and drops trailing punctuation. It replaces the two different Python `_norm` functions (`services/medicines.py:255`, `services/leakage.py:58`). |
| Files | `documents.path` and `intake_captures.path` hold relative paths only. A CHECK refuses absolute paths and `..` (carried over from 434116c). Today the code stores absolute paths. |

### 5.3 Events are write-once
**A trigger allows an event's content to change only inside the transaction that inserted it.** The approval hooks need this, because they fill in payload keys before commit (`approval/f04_progress.py:90`, `services/transcription.py:125`, `routes/platform.py:328`). After that, the only change allowed is approved → superseded.

**The trigger compares `created_xact`,** the top-level transaction id. An insert trigger stamps it, so the application cannot forge it. The first version compared `xmin` instead, and the verification showed it wrongly refused rows inserted inside a savepoint (SQLAlchemy `begin_nested`).

**One code path breaks this rule today:** reviewing a lab result edits the old event's payload (`routes/labs.py:43`). In this design, a review is a new `result_review` event, and the projector marks the observation as reviewed (section 12).

## 6. Tables

The full definitions are in [`schema.sql`](clinical-db/schema.sql). Every column the app stores today has a place. Exceptions:
- the patient's allergy and problem lists, which become facts;
- a few columns renamed for clarity, such as `attending` → `attending_name` and `approved_by` → `approved_by_name`.

**Core and record**

| Table | Purpose | Notable rules |
|---|---|---|
| `tenants` | One row per hospital: name, time zone, `demo` or `production` | Replaces 434116c's single-row `deployment_info` |
| `users` | Staff and system identities | Replaces the list in `services/identity.py`; role list as there |
| `patients` | Demographics only | No allergy or problem lists: those are now facts. MRN is unique per hospital |
| `encounters` | Visits | `kind` is OPD, IPD, ICU, DAYCARE or ER |
| `documents` | Stored files and what was read from them | Relative path, hash, size, OCR status, raw text, extracted fields, who confirmed |
| `timeline_events` | The record | `jsonb` payload, write-once, an event can be superseded at most once |
| `drafts` | Notes before signing | All of today's columns, with `jsonb` content and tenant keys |

**Notes, facts and findings**

| Table | Purpose | Notable rules |
|---|---|---|
| `notes` | One row per signed note of any type | `event_status` follows the event through a foreign key with `ON UPDATE CASCADE`, so the two can never disagree. The visit may be empty, because `add_event()` accepts `encounter_id=None` |
| `note_claims` | One row per claim: section, ordinal, text, origin, confidence, sources | Full-text `search` column with a GIN index |
| `concepts`, `concept_aliases`, `concept_relations` | Drug, class, substance, lab and condition dictionary | Relations: `member_of` (flucloxacillin → penicillins), `interacts_with`, `renal_limit` (`{"below": 30}`) |
| `allergy_facts` | Allergen, reaction, criticality | `substance_text IS NULL` with `assertion = 'negated'` means "no known allergies" |
| `medication_facts` | Orders (home, inpatient, discharge), administrations, reconciliation decisions, plan actions | Each `fact_kind` has its own status vocabulary (one CHECK) |
| `condition_facts` | Complaints, provisional, admission, past and discharge diagnoses, problem list | `role` and `clinical_status` |
| `observation_facts` | Vitals, results, device readings and the F7 chart categories | `value_num` **and** `value_text` (results are sometimes numbers, sometimes text today). The primary key includes `effective_at`, ready for monthly partitions |
| `procedure_facts` | Procedures | Billing code kept for the leakage check |
| `order_facts` | Investigations, referrals and record requests, as ordered | What was ordered and by which note; open or closed is the workflow table's status |
| `instruction_facts` | Diet, follow-up, general advice, red flags, nursing | |
| `consent_facts` | Consent type, granted (affirmed) or refused (negated), by whom | `current_consents` gives the latest per type |
| `contradiction_rules`, `findings` | Rule catalogue and detected problems | `dedupe_key` is the rule plus its sorted evidence event ids, so it survives a rebuild; a `fingerprint` change reopens the finding |

**Columns every fact table shares:**
- `source_event_id`: deleting the event deletes the fact.
- `source_claim_id`: required when the fact was extracted from a claim.
- `assertion`: `affirmed` or `negated`.
- `provenance`: `structured`, `extracted` or `manual`.
- `verification`: `unverified`, `verified` or `refuted`.
- `projector_version`, `effective_at`, `recorded_at`.

**Contradiction rules trust only facts that are structured, or that a person has verified.**

**Workflow, billing and platform**

| Table | Purpose | Notable rules |
|---|---|---|
| `tasks` | F15 ward tasks | Status list matches `services/tasks.py` (proposed → accepted → acknowledged → in progress → completed / cancelled); links to the proposing note, the draft and the completion event |
| `alerts` | F5 rule alerts | Unique `dedupe_key` per hospital; kept until decision C1 |
| `investigation_requests`, `referrals`, `document_requests` | F10, F11 and record requests | The authority for "still open"; read by `open_requests` |
| `f06_reconciliation_decisions` | F6 decisions | `decision` is continue, hold, stop or change; the `fingerprint` reopens an item when its facts change |
| `tariff_items` | Price list | Per hospital; `kind` is procedure, medication, investigation, consult or bed_day |
| `bill_line_items`, `claim_reviews` | Bill lines and claim pack reviews | Money is `numeric(12,2)` |
| `credit_account`, `credit_ledger` | Usage credits | One account per hospital; the balance can never go negative |
| `intake_captures` | Front-desk recordings and documents before registration | New table (today: files). An audio capture must carry who consented and when |
| `transcription_jobs` | Async transcription and delivery | Either a patient or an intake capture: the `intake:<id>` placeholder patient id becomes `intake_id` |
| `llm_calls` | Every model call: prompt version and hash, inputs, outputs, tokens | Holds patient text, so it is hospital data |
| `audit_entries` | Who did what | A trigger refuses updates and deletes in a production hospital; a demo hospital can still be reset |
| `integration_syncs`, `outbound_messages` | S17 inbound and outbound | Outbound payload stays byte-exact `json` |

## 7. One definition of "current"

**A fact is current when its source event is `approved`.** Where facts replace each other, the newest one for the same key wins. Five views apply this rule; `open_requests` (section 9) does the same for workflow state.

| View | Key | Replaces today |
|---|---|---|
| `current_allergies` | One row per patient, assertion and substance. The verified, then newest, mention stands for the others | `Patient.allergies`, plus `allergy_record` scans in `claims.py`, `rules.py` and `context.py` |
| `current_medication_orders` | Newest order per (visit, context, drug) | `get_state()` medicine replay (`timeline.py:177`), which treats only `stopped` as inactive and ignores superseded rows |
| `open_medication_plan_actions` | Approved, `status = 'open'` | Seed-only `plan_actions` reads in `claims.py:213` and `rules.py:287` |
| `latest_observations` | Newest per (visit, category, label) | `latest_labs` in `get_state()` |
| `current_consents` | Newest per (patient, consent type) | The consent checks in `routes/platform.py` |

**The same allergy is usually recorded several times:** at registration, in the allergy record, and in the F2 verification. Because `current_allergies` keeps one row per substance, a rule fires once per allergy, not once per mention. The coverage check confirms this across every test (section 14.1).

When a note is superseded, its facts drop out of these views immediately, with no extra writes. The verification checks this: superseding the round note clears the hold contradiction.

These are plain views. Materialising them is a later step, taken only if a measured page needs it.

## 8. Concept dictionary and contradiction rules

**The dictionary**
- `concepts` gives each drug, drug class, substance, lab, procedure, study, condition and specialty one id. It has a `norm_key` and optional `code_system` and `code` columns.
- `concept_aliases` maps other spellings to a concept, for example "penicillin" the allergen → the penicillins class.
- `concept_relations` holds the clinical knowledge that is in Python today.

| Today | Becomes |
|---|---|
| `rules.PENICILLIN_DRUGS` | `member_of` → `class_penicillins` |
| `rules.INTERACTION_PAIRS` | `interacts_with`, stored in both directions |
| Metformin with eGFR below 30 (R1) | `renal_limit` → `lab_egfr`, `{"below": 30}` |
| `discharge_form.NARCOTICS`, `HIGH_RISK` | `member_of` → `class_narcotics`, `class_high_risk` |
| `leakage.py` code maps (`PROCEDURE_CODES`, `STUDY_CODES` …) | `concepts.code_system = 'tariff'` |

**The rules.** Each rule is a view in [`queries.sql`](clinical-db/queries.sql). All rules return the same shape: rule, patient, visit, the two facts, and the evidence event ids. `rule_results` unions them all.

| Rule | What it finds | Replaces | Generalised |
|---|---|---|---|
| `allergy_vs_nka` | A recorded allergy and a "no known allergies" fact for the same patient | `claims.py` allergy contradiction (regex), `rules.py` R5 | Reads the negated fact instead of matching phrases |
| `allergy_vs_order` | An active order for the allergen, or for a drug in its class | R2 | Any class, not only penicillin |
| `hold_vs_active_order` | An open plan to hold or stop a drug whose order is still active | `claims.py` plan and text hold contradiction, R6 | Any drug, not only metformin |
| `interaction` | Two active orders that interact | R4 | From `concept_relations` |
| `renal_limit` | An active order whose renal limit the latest result crosses | R1 | Any drug that has a `renal_limit` |
| `unreviewed_abnormal` | Latest result abnormal and not reviewed | R3 | |

**Findings lifecycle.** The findings writer reproduces how `rules._apply` works today:
- After each projection, it upserts that patient's `rule_results` into `findings`, keyed by `dedupe_key`: the rule plus the sorted evidence event ids. Event ids never change, so a rebuild keeps every finding, including its dismissal.
- It resolves findings the rules no longer return.
- It reopens a finding when its `fingerprint` changes.

Whether `findings` also replaces `alerts` and the F6 discrepancy decisions is decision C1.

**Kept in code:** the billing-documentation check (`claims.py:270`) compares bill lines, not clinical facts.

## 9. Discharge by query

| Discharge section | Source | Today |
|---|---|---|
| Diagnoses | `discharge_diagnoses`: `condition_facts` with role discharge, admission or provisional, de-duplicated by name; the discharge role wins | `assessment` from notes, among the 120 newest events |
| Hospital course | `note_claims` of round and progress notes for the visit, in order | `round_note.note_claims` |
| Procedures | `procedure_facts` | `procedure` events |
| Investigations | `latest_observations` (`category = 'lab'`) | `latest_labs` |
| Medicines at discharge | `discharge_medication_changes`: new, not continued, stopped, on hold, changed or continued, each compared with the home medicine. The signed list is kept as `medication_facts` with context `discharge` | `_still_active()` and `discharge_form` (which uses a different stop rule) |
| Pending | `discharge_pending`: unreviewed results **plus every open request**: investigations, referrals and record requests, read from their workflow tables through `open_requests` | Only unreviewed labs; open requests and referrals are missed |
| Follow-up, diet, red flags | `instruction_facts` | The `_FOLLOW_UP` regex; diet only by substring |

**Why pending reads the workflow tables.** An investigation is exported and a record is matched without any event being written. So `order_facts`, which come from events, cannot tell whether a request is still open. The workflow row can. When the row closes, the item drops out with no further write; the verification checks this. Decision C12 proposes writing an event for each status change later, so that the record holds the full history as well.

All sections are filtered by visit. This removes two problems:
- the cut to the 120 newest events (`context.py:199`);
- the printed form reading every visit of the patient (`discharge_form.py:139`).

## 10. Scale, in two phases

**Phase 1: one hospital (what the schema is now)**
- One PostgreSQL database with one tenant row.
- Row-level security is enabled and forced on all 34 hospital tables. Each request sets `SET LOCAL app.tenant_id` in `get_db()`. A request with no tenant sees nothing. A check in `verify.sql` fails if any table with `tenant_id` lacks it.
- Every index starts with `(tenant_id, patient_id, …)`, matching the per-patient pages. The main ones:

| Index | Serves |
|---|---|
| `timeline_events (tenant_id, patient_id, encounter_id, type, status, occurred_at DESC)` | Timeline and note lists per visit |
| `medication_facts (tenant_id, patient_id, encounter_id, fact_kind, drug_key, effective_at DESC)` | Current orders, hold rule, discharge medicines |
| `observation_facts (tenant_id, patient_id, encounter_id, category, label_key, effective_at DESC)` | Latest results, renal rule, F7 sheet |
| `observation_facts (tenant_id, patient_id) WHERE review_status = 'unreviewed'` | Pending results |
| `investigation_requests`, `referrals`, `document_requests (tenant_id, patient_id, encounter_id, status)` | Open requests, discharge pending |
| `tasks (tenant_id, assignee_role, status, queue_rank)` | The task queue per role |
| `note_claims USING gin (search)` | Searching notes |
| `findings (tenant_id, patient_id, status, rule_code)` | Open problems per patient, dashboard |
| `outbound_messages (tenant_id, status, next_attempt_at) WHERE status IN ('queued','failed')` | The outbox sender |

**Phase 2: many hospitals**
- Hash-partition `timeline_events`, `note_claims`, the fact tables and `audit_entries` on `tenant_id`. No key changes, because `tenant_id` already leads every key.
- Range-partition `observation_facts` by month. Device readings will make it the largest table, and its key already includes `effective_at`.
- PgBouncer in transaction mode, which `SET LOCAL` supports. A read replica for dashboards and reports.
- A GIN index on `timeline_events.payload` only if a measured query needs one.
- One database per hospital is still possible for a hospital that requires it, with the same schema (decision C3).

## 11. Write path and rebuild

**Projection happens in one place.**
- Events are created in exactly two places: `add_event()` (`services/timeline.py:107`) and the seed's `_event()` (`seed.py:60`). Every writer goes through one of them.
- A SQLAlchemy session `after_flush` hook projects each new `TimelineEvent` into notes, claims and facts in the same transaction. It re-projects an event whose payload changed in that same transaction.
- A status change needs no projection, because the views join the event's status.

**Every event type has a declared outcome.** The projector's `REGISTRY` (`tools/project.py`) lists every event type as one of three things:
- a note type;
- a fact handler;
- record-only, where another table holds the state or the event is a file.

An unknown type stops the projector. `tools/coverage.py` reads the backend code for every type it can write and fails if one is missing. Today it finds 36 types, and all are listed.

| Event type | Rows produced |
|---|---|
| Note types: `consult_note`, `admission_note`, `round_note`, `progress_note`, `nurse_progress_note`, `nursing_note`, `reconciliation`, `icu_flow_sheet`, `discharge_summary`, `investigation_request`, `referral`, `referral_consult`, `document_review`, `claim_review`, `revenue_review`, `note` | `notes`, plus one `note_claims` row per claim. Claims are found anywhere in the payload: a dict with `text` (or `description` / `explanation` in F12 / F13), a string in a list, or a document field. Layout keys (`header`, `report`, `not_documented` …) are skipped |
| Note sections `assessment`, `chief_complaint(s)`, `previous_diagnosis`, `provisional_diagnosis`, discharge "Admission / Discharge diagnosis" | `condition_facts`, linked to the claim |
| Note sections `follow_up`, `red_flags` | `instruction_facts`, linked to the claim |
| Payload `assertion = "no_known_allergies"` (F1–F4 approval, `approval/f05_assertion.py`) | Negated `allergy_facts` with no substance |
| `plan_actions[]` | `medication_facts`, `fact_kind = 'plan_action'` |
| `admission_note.allergies_to_verify[]` | `allergy_facts`, verified when the clinician verified it |
| `progress_note.orders[]` | `order_facts` investigation |
| `discharge_summary.medications[]` | `medication_facts` order with context `discharge` |
| `allergy_record` | `allergy_facts`: verified when `payload.verified` is true |
| `registration` | `allergy_facts` per listed allergy ("Penicillin – rash" → substance and reaction), negated fact for "no known allergies", `condition_facts` role `problem_list` |
| `med_order` | `medication_facts` order, status mapped |
| `medication_administration` | `medication_facts` administration: given, held or refused |
| `reconciliation_decision` | `medication_facts` decision |
| `lab_result`, `vitals`, `device_reading` | `observation_facts`: reference range parsed into low/high; numeric values go to `value_num`; device categories as F7 charts them |
| `procedure` | `procedure_facts` |
| `investigation_request`, `referral`, `document_request` | `order_facts` |
| `nursing_chart` | `instruction_facts` kind `nursing`, one per entry |
| `consent` | `consent_facts` |
| Record-only: `transcript`, `admission`, `referral_update`, `task_completed`, `billing`, `discharge_report`, `progress_report` | The event only. `transcription_jobs`, `encounters`, `referrals`, `tasks`, `bill_line_items` and `documents` hold the state |
| `patient_lists_import` (migration only) | Today's `patients.allergies` and `problems` lists, as allergy and condition facts |
| `result_review`, `fact_review` (new, written by the changed code) | Mark an observation reviewed, or confirm or refute an extracted fact |

**An event that lacks its typed field stays in the record with no facts, and the projector reports it.** For example, a `lab_result` with no `name` produces nothing. Values are never guessed. In the test data this happens only to three fixture events with empty payloads.

**Rebuild.** A command replays events for one patient, or for all of them, in `occurred_at` order. It deletes their facts first. It runs on every projector version change, and it is the backfill for existing data. Three rules make a rebuild lossless:
- **Fact ids are stable:** each id is a hash of the source event id, the fact table and the fact's position in that event. A rebuild gives every fact the same id, so `findings.fact_a_id` and `fact_b_id` still point at the right rows.
- **Findings are keyed by evidence event ids**, not fact ids (section 8), so open, resolved and dismissed states survive.
- **A person's decision about a fact is an event**, not an edit of the fact. Confirming an extracted fact, refuting an allergy and reviewing a result each write an event (`fact_review`, `result_review`), which the projector replays. Otherwise a rebuild would wipe `verification = 'refuted'`, which `current_allergies` relies on.

## 12. Migration from today's SQLite

The facts layer needs PostgreSQL features: row-level security, generated `tsvector`, `xid8`, `DISTINCT ON`. PostgreSQL therefore comes first.

| Step | What happens | Safety net |
|---|---|---|
| M0 | PostgreSQL with Alembic. All of today's tables move under one tenant, copied from a **copy** of the SQLite file. Intake `meta.json` files become `intake_captures` rows. Absolute file paths become relative. The users list becomes `users` rows | Row counts and byte checks, as listed in 434116c section 16. First count orphan rows (rows whose patient, visit or event is missing), which SQLite allows and PostgreSQL refuses. The `--capture` load in section 14.1 shows the rest of the tests' data fits |
| M1 | **Shadow write**: the projector fills notes, claims and facts, and every reader stays as it is. The patient allergy and problem lists are imported as one migration event per patient | A nightly comparison of `rule_results` against `rules.py` alerts and `claim_prep()` contradictions, i.e. `verify.sql` run on real data |
| M2 | Switch readers one at a time: contradictions → `findings`; F9 and the printed form → discharge views; `get_state()` → `current_*` views; dashboard | Each switch keeps the old function as the comparison until they agree |
| M3 | Remove `patients.allergies` and `problems` (a compatibility view serves the API meanwhile). Remove the Python phrase matchers **only after** the extraction step (C2) is live | Until then, a hold written only as text is caught by today's regex and not by the SQL rule, because only the seed writes structured `plan_actions` |
| M4 | Phase 2 partitioning, when a second hospital arrives | |

**Code that will change** (none of it changed yet):
- `db.py`: engine, Alembic, the session hook, and `SET LOCAL app.tenant_id`.
- `models.py` and `models_ext/`: tenant keys, `Numeric` money, new tables `intake_captures`, `users` and the fact tables.
- A new `services/facts/` package: the projector registry (as `tools/project.py`) and the findings writer.
- `services/intake.py`: a row instead of a `meta.json` file.
- `routes/platform.py` and `services/transcription.py`: `intake_id` instead of the `intake:<id>` patient id.
- `services/identity.py`: users from the table.
- `routes/documents.py`, `services/intake.py`, the note writers: store relative paths.
- `routes/labs.py`: review becomes a `result_review` event.
- Readers switched in M2: `claims.py`, `rules.py`, `cached/f09_discharge.py`, `discharge_form.py`, `timeline.get_state()`, `routes/hospital.py`.

## 13. Files kept outside the database, and what 434116c contributed

**Files stay in file storage**, under the uploads folder:
- uploaded scans (F8);
- signed note pages and printed reports (F1, F2, F9, F11, progress);
- intake recordings and documents.

The database keeps each file's relative path, plus a hash and size where known. It never keeps the bytes.

**Carried over from 434116c** (author: NEHANITHA SUGUMARAN), still required:
- text ids
- consent invariants for audio intakes (434116c section 6.1), now a CHECK on `intake_captures`
- MRN allocation with a savepoint and bounded retry
- deferrable foreign keys, so the demo reset keeps working
- blank name or sex returning 422
- relative file paths and the containment check, now a CHECK
- append-only audit in production, now a trigger
- production deletion protection
- the SQLite-copy-only migration rule

**434116c's 25 tables in this design:**

| 434116c table | Here |
|---|---|
| `timeline_events`, `drafts`, `encounters`, `documents`, `users` | Kept: `tenant_id`, `jsonb`, `timestamptz`; events also become write-once; documents gain the F8 OCR columns |
| `patients` | Changed: allergy and problem lists become facts |
| `consultation_notes` | Replaced by `notes`, which covers every note type, not only OPD |
| `deployment_info` | Replaced by `tenants.environment` |
| `intake_captures`, `transcription_jobs`, `audit_entries`, `llm_calls` | Defined in `schema.sql`: intake consent CHECK, `intake_id` instead of a placeholder patient id, append-only audit trigger |
| `alerts`, `f06_reconciliation_decisions` | Defined; kept until decision C1 (may merge into `findings`) |
| `tasks`, `document_requests`, `investigation_requests`, `referrals`, `bill_line_items`, `claim_reviews`, `credit_account`, `credit_ledger`, `tariff_items`, `integration_syncs`, `outbound_messages` | Defined, with tenant keys, status CHECKs and `numeric` money; `outbound_messages.payload` stays `json` |

## 14. Verification results

Run on 2026-12-07 on a throw-away `postgres:18` container (PostgreSQL 18.7).

**`verify.sql`, on the seeded patient: 32 of 32 checks pass.** To reproduce:
1. `oracle.py` seeds a new SQLite database (never `backend/medibytes.db`) and records what today's code returns.
2. `project.py` projects the seeded rows, all tables.
3. Load `schema.sql`, `queries.sql` and the projected rows.
4. Run `verify.sql`.

| Check | Today's code | SQL result |
|---|---|---|
| Allergy contradiction | `contradiction_allergy` / R5: `evt_seed_allergy`, `evt_seed_nursing_contradiction` | Same, even though the migrated patient allergy list mentions penicillin a second time |
| Hold contradiction | `contradiction_plan_metformin` / R6: `evt_seed_round`, `evt_seed_med_metformin` | Same |
| Allergy vs order | R2: `evt_seed_med_flucloxacillin` | Same, **and** cites the allergy record (intended) |
| Interaction | R4: warfarin + ibuprofen | Same |
| Renal limit | R1: metformin + eGFR 22 | Same |
| Unreviewed abnormal | R3: creatinine | Same |
| Active medicines | `get_state()`: Amlodipine, Flucloxacillin, Ibuprofen, Metformin, Warfarin | Same |
| Home medicines | `get_state()`: Amlodipine, Atorvastatin, Ibuprofen, Metformin, Warfarin | Same |
| Discharge medicines | not computed today | Flucloxacillin new, Atorvastatin not continued, 4 continued |
| Pending | F9: creatinine only | Creatinine, **plus** renal ultrasound (approved), nephrology referral (sent) and pre-authorisation letter (overdue). Completing the referral and matching the letter removes them |
| Diagnoses | 3 strings repeated across notes | 3, de-duplicated |
| Search "hold metformin" | n/a | Consult and round notes |
| Editing a committed event | allowed today | Refused |
| Superseding the round note | n/a | The note row follows, and the hold contradiction clears |
| Creating transaction fills in the payload | n/a | Allowed, also inside a savepoint |
| Demo reset, in `seed._clear()`'s exact order over all 18 tables it clears | Works on SQLite | Passes with deferred keys; immediate checks would refuse it |
| Row-level security, as a non-superuser role | n/a | Another hospital: 0 rows. No hospital: 0 rows. Own hospital: all 38 events, 4 tasks, 11 prices. Every table with `tenant_id` has it forced |
| Audit in a production hospital | n/a | Deleting audit entries is refused |
| Intake audio without consent; transcription job with neither patient nor intake; absolute or `..` file path | n/a | All refused |

### 14.1 Every feature: what the test suite writes

**Method:**
1. Run the backend test suite (753 tests, every feature) with `tools/capture_plugin.py`. It reads each test's final database at teardown. Tests use their own temporary database.
2. `project.py --capture` loads each test as its own hospital, in its own transaction, so a refused row names its test.
3. `coverage.sql` checks the result.

**Results:**
- **750 of 753 tests load completely.** That is 25,305 events, 4,075 notes, 11,866 claims, 33,672 facts and 51,941 workflow and platform rows.
- **The other 3 tests are refused, correctly.** Each plants a row for a patient that does not exist (`pat_joseph`, `pat_anita`) to test patient isolation. SQLite has no foreign keys, so it accepts such orphans; PostgreSQL refuses them. Real data may hold orphans too, so M0 must count them before copying.
- **All 15 checks in `coverage.sql` pass:**
  - every event that carries its typed field produced at least one fact, for all 14 fact-producing types;
  - every signed note of all 16 note types has its notes row;
  - each new fact kind appears: medicine doses given, held and refused; F6 decisions; the signed discharge medicine list; nursing chart instructions; investigations ordered in a progress note; referrals; registration allergies and "no known allergies"; problem lists; recording consent; fields read from scanned documents;
  - a recording made before registration is stored against its intake capture;
  - no allergy rule fires twice for one allergy;
  - every rule and discharge view runs across all 750 hospitals.
- **`tools/coverage.py` finds 36 event types in the backend code, and every one is in the projector's registry.** The tests write 31 of them; `patient_lists_import` is the migration's own. The other 5 are the approved F6, F7, F12 and F13 notes and the append-only `result_review` event (see Not verified).

**What the first run found and the schema now handles.** Each item came from real rows:
- a `claim_reviews` status longer than the first column allowed (`needs_clarification`);
- a completed task with no completion time (including the seeded one), so that rule was dropped;
- a note event with no visit (a fixture, but `add_event()` accepts one), so the note's link to its event no longer depends on the visit;
- device chart category `medication`;
- investigation statuses `draft` and `requested`, and record-request status `overdue`;
- the patient allergy list writing "Penicillin — rash" with a long dash.

**Test fixtures that the schema rightly refuses or the projector skips:**
- 3 events with status `draft` or `retracted`, which the code never writes; tests plant them to prove readers ignore them;
- visit kinds `Daycare` and `inpatient` from the bed-day test, mapped to `DAYCARE` and `IPD`;
- 3 `lab_result` events with empty payloads.

### 14.2 Scale

`scale_check.sql` clones the seeded patient 20,000 times, including its workflow rows. That is 760,038 events, 1,000,050 facts, 340,017 claims and 60,003 request rows. It was rerun after this revision changed `current_allergies` and `discharge_pending`. Timings on single cloned patients, over three or four runs; the slowest run of each was the first, with a cold cache:

| Query | Time |
|---|---|
| All six rules (`rule_results`) | 27–61 ms |
| Discharge medicine changes | 1–3 ms. The first version took 3.3 s, because its `FULL JOIN` stopped the patient filter reaching the index; it was rewritten as one grouped pass |
| Discharge pending, including the three workflow tables | 3–7 ms |
| Claim full-text search | 4–28 ms |

**Not verified:**
- Real patient data. The checks use the seeded patient, its clones, and the test suite's data.
- Approved F6, F7, F12 and F13 notes. The tests create these drafts but never approve them. Their payload shapes were read from the drafts, and the generic claim walker handles them, but no such event was loaded.
- `intake_captures` from real `meta.json` files. The capture has transcription jobs only, so the loader builds each intake row from its job.
- An application-side projector or session hook. `project.py` is a reference script, not app code.
- Extraction from free-text claims (not built).
- Notes where a plan or allergy statement exists only as text. The seed has the structured fields, so the 6-of-6 match does not show how the rules behave on text-only notes.
- Concurrency, partitioning and replicas (phase 2).

## 15. Decisions confirmed for implementation

The project lead approved every proposed answer below on 2026-12-08. The choices are recorded here so the schema and implementation stay aligned.

| # | Decision | Why it matters | Agreed |
|---|---|---|---|
| C1 | Should `findings` replace `alerts` and the F6 discrepancy decisions? | One lifecycle for every detected problem, or three | Yes, in M2, after a period of shadow comparison |
| C2 | Who confirms facts extracted from free-text claims, and in which screen? | Unconfirmed extracted facts are ignored by the rules, so plans written only as text are not checked | Clinician confirms in the draft review screen before signing |
| C3 | Many hospitals in one database (row-level security), or one database per hospital? | Operations and isolation | One database with row-level security; per-hospital database available on request |
| C4 | Convert today's naive IST times to `timestamptz` as IST? | Needed for more than one time zone | Yes |
| C5 | Adopt SNOMED CT, RxNorm and LOINC codes? | Interoperability; licensing to be confirmed | Later; the columns are ready |
| C6 | Lab review as a new `result_review` event? | Required by write-once events | Yes |
| C7 | Remove `patients.allergies` and `problems` after M2? | One allergy source | Yes, with a compatibility view meanwhile |
| C8 | Should allergy-vs-order also check home medicines? | R2 checks them today | Yes; the view already does |
| C9 | When to partition `observation_facts`? | Device readings grow fastest | At 50M rows or the second hospital, whichever is first |
| C10 | Final list of encounter kinds | The recent OPD bed-day fix showed that kinds matter for billing | OPD, IPD, ICU, DAYCARE, ER; old spellings mapped at M0 |
| C11 | Should "no known allergies" at registration count against a later allergy record? | A new contradiction today's code does not raise: R5 reads only note assertions | Yes: the front desk statement was wrong and someone should know |
| C12 | Write an event for each workflow status change (investigation exported, record matched)? | Today the record has no history of these; pending must read the workflow tables | Yes, later; the views already work without it |
| C13 | Move the staff list from code to the `users` table, with logins? | Needed for a second hospital and for `*_user_id` columns | Yes, in M0 |
