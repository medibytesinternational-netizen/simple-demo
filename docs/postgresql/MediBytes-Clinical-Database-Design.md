# MediBytes Clinical Database Design: structured notes for discharge and contradictions

**Document type:** design for team-lead review. No application code has been changed.
**What has been run:** the schema, the queries and the checks in [`clinical-db/`](clinical-db/) were run on a throw-away PostgreSQL 18.7 database. They were compared against today's code for the seeded patient. Results are in section 13.
**Relation to the earlier design:** this is a new design, not an edit of [`MediBytes-OPD-PostgreSQL-Design-REVISED.md`](MediBytes-OPD-PostgreSQL-Design-REVISED.md) (commit 434116c). That document is left unchanged. Its checked findings are carried over and credited in section 11.

| File | What it is |
|---|---|
| [`clinical-db/schema.sql`](clinical-db/schema.sql) | Tables, keys, triggers, `current_*` views and row-level security |
| [`clinical-db/queries.sql`](clinical-db/queries.sql) | The six contradiction rules and the discharge sections as SQL views |
| [`clinical-db/verify.sql`](clinical-db/verify.sql) | 24 pass/fail checks against today's code's output |
| [`clinical-db/scale_check.sql`](clinical-db/scale_check.sql) | Clones the seeded patient 20,000 times and times the per-patient queries |
| [`clinical-db/tools/`](clinical-db/tools/) | `oracle.py` records today's output on a freshly seeded database. `project_seed.py` turns the seeded rows into facts (the reference projector) |

---

## 1. Summary

Each clinical note is stored today as one JSON `payload` on `timeline_events`. Two important jobs, the discharge summary and contradiction checking, read those payloads in Python. This causes four problems:

- **Contradictions are found by matching text.** For example, the regex "no known allergies" (`services/claims.py:14`) and `stop|hold <drug>` (`claims.py:23`, `rules.py:328`). Two rules only work for one drug: R6 is hard-coded to metformin and R2 to penicillin.
- **"Current" means something different in each reader.** Some readers filter superseded notes in Python, some in SQL, and `get_state()` does not filter them at all. A held drug is spelled `on_hold`, `held` or `discontinued`, depending on the writer.
- **Allergies are kept in three places.** They are strings on `patients.allergies`, `allergy_record` events, and draft `allergies_to_verify`.
- **It does not scale.** Every filter runs in Python over `list_events(limit=1000)`. F9 cuts its input to the 120 newest events, so on a long stay the admission diagnosis can drop out. `/dashboard` makes 4 full scans plus one loop per patient. `timeline_events` has no index on type, status or time.

**This design adds three layers.** The event stays the record. Every note is also stored as rows: one per note and one per claim. Every clinical fact becomes a typed row: an allergy, a medicine order, a diagnosis, a result, a procedure, an order or an instruction. These facts are derived from the events and can be rebuilt at any time. Contradiction rules and discharge sections become SQL views over the facts. Every table carries `tenant_id` from day one, so the same schema runs one hospital now and many hospitals later without changing a key.

**Results on the seeded patient:** all six rules find today's contradictions and alerts R1–R6, citing the same evidence events; one rule also cites the allergy record. Current medicines match `get_state()`. This holds because the seed records the metformin hold as a structured plan action. On real notes, where a plan is often written only as text, the hold rule needs the extraction step (decision C2), and the Python phrase matcher stays until then (section 12). The discharge pending list also finds the open renal ultrasound and the overdue pre-authorisation letter, which today's F9 misses.

**Results at scale:** with the patient cloned to 760k events and 920k facts, the per-patient queries take 3–35 ms (section 13).

## 2. Goals and non-goals

**Goals**
1. Store every clinical note (OPD consult, admission, round, progress, nursing, referral, investigation, discharge) as structured rows that are easy to retrieve.
2. Build the discharge summary by query, for one visit, with nothing silently cut off.
3. Detect contradictions by query, for any drug or allergen, using typed facts instead of phrases.
4. Use one definition of "current" and one normalisation of names.
5. Scale in two phases: one hospital now, many hospitals later, without changing keys.

**Non-goals**
- An AI extractor that turns free-text claims into facts. The schema has a place for extracted facts (`provenance = 'extracted'`, linked to their claim), but building the extractor and its confirmation screen is separate work (decision C2).
- Clinical coding (SNOMED CT, RxNorm, LOINC). Concepts have optional code columns, filled in later (decision C5).
- Billing and claims tables. They are carried over unchanged (section 11).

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
    concepts ||--o{ concept_relations : "member_of / interacts_with / renal_limit"
    FACTS ||--o{ findings : "rules find"
    FACTS {
        table allergy_facts
        table medication_facts
        table condition_facts
        table observation_facts
        table procedure_facts
        table order_facts
        table instruction_facts
    }
```

| Layer | Tables | Who writes it | Can it change? |
|---|---|---|---|
| **Record** | `timeline_events` | The existing writers, unchanged | Write-once (section 4.3) |
| **Notes** | `notes` (one row per signed note of any type), `note_claims` (one row per claim) | The projector, from the note event | Rebuilt from the event |
| **Facts** | 7 typed fact tables | The projector, from typed payload fields. Free-text claims become facts only through a versioned extractor whose output a person confirms | Rebuilt from the events |
| **Findings** | `findings`, `contradiction_rules` | The findings writer, from the rule views | Status: open / resolved / dismissed |

A **claim** is the unit every note is built from today: `{text, source_event_ids, source_segment_ids, confidence, human_authored, origin}`. `note_claims` stores claims as they are, so every existing note can be stored this way immediately. A claim is also searchable by full text.

**Typed fields exist today only for** medicines, results, vitals and device readings, allergies, procedures and requests. Facts come from those fields. A plan such as "hold metformin" becomes a fact only if the note has a structured `plan_actions` entry; only seed data writes one today. Otherwise it stays a claim until it is extracted and confirmed.

## 4. Conventions

### 4.1 Keys and tenants
- Every table that belongs to a hospital has `tenant_id`. Its primary key starts with `tenant_id`, and every foreign key includes it.
  - A row can therefore never point at another hospital's row.
  - PostgreSQL requires the partition key in every primary key and unique constraint. Including `tenant_id` now means the tables can be hash-partitioned on it later without changing a key. This is the change that is expensive to add afterwards.
- Composite foreign keys also include `patient_id`, for example `(tenant_id, source_event_id, patient_id)`. A fact can only point at an event of the same patient.
- Foreign keys between tenant tables are `DEFERRABLE INITIALLY DEFERRED`, as in 434116c, so they are checked at commit. The demo reset (`seed._clear()`) deletes `documents` before the events that point at them, and patients before the tables that refer to them. Immediate checks refuse that order; the verification shows both outcomes.
- Existing text ids are kept (`pat_…`, `enc_…`, `evt_…`), because URLs, stored file names and the frontend depend on them. This is carried over from 434116c.
- `concepts`, `concept_aliases`, `concept_relations` and `contradiction_rules` are shared reference data, so they have no `tenant_id`.

### 4.2 Types
| Item | Rule |
|---|---|
| Times | `timestamptz`. Each hospital's display time zone is stored in `tenants.timezone`. Existing values are naive IST and are converted as IST (decision C4). |
| JSON | `jsonb`, so payloads can be queried and indexed. Only `outbound_messages.payload` stays `json`, because those exact bytes are sent to other systems. |
| Status words | One vocabulary per column, enforced by CHECK. Old spellings are mapped once, by the projector: `held` → `on_hold`, `discontinued` → `stopped`. |
| Names | One SQL function, `norm_key(text)`: trims, lower-cases, collapses spaces and drops trailing punctuation. It replaces the two different Python `_norm` functions (`services/medicines.py:255`, `services/leakage.py:58`). |

### 4.3 Events are write-once
A trigger allows an event's content to change only inside the transaction that inserted it. The approval hooks need this, because they fill in payload keys before commit (`approval/f04_progress.py:90`, `services/transcription.py:125`, `routes/platform.py:328`). After that, the only change allowed is approved → superseded.

The trigger compares `created_xact`, the top-level transaction id. It is stamped by an insert trigger, so the application cannot forge it. The first version compared `xmin` instead, and the verification showed it wrongly refused rows inserted inside a savepoint (SQLAlchemy `begin_nested`).

**One code path breaks this rule today:** reviewing a lab result edits the old event's payload (`routes/labs.py:43`). In this design, a review is a new `result_review` event, and the projector marks the observation as reviewed (section 12).

## 5. Tables

The full definitions are in [`schema.sql`](clinical-db/schema.sql). Summary:

| Table | Purpose | Notable rules |
|---|---|---|
| `tenants` | One row per hospital: name, time zone, `demo` or `production` | Replaces 434116c's single-row `deployment_info` |
| `users` | Staff and system identities | Role list as in `services/identity.py` |
| `patients` | Demographics only | No `allergies` or `problems` lists: those are now facts. MRN is unique per tenant |
| `encounters` | Visits | `kind` is OPD, IPD, ICU, DAYCARE or ER |
| `documents` | Stored files | Relative paths only (pattern carried over from 434116c) |
| `timeline_events` | The record | `jsonb` payload, write-once, an event can be superseded at most once |
| `drafts` | Notes before signing | Unchanged except `jsonb` and tenant keys |
| `notes` | One row per signed note of any type | `event_status` follows the event through a foreign key with `ON UPDATE CASCADE`, so the two can never disagree |
| `note_claims` | One row per claim: section, ordinal, text, origin, confidence, sources | Full-text `search` column with a GIN index |
| `concepts`, `concept_aliases`, `concept_relations` | Drug, class, substance, lab and condition dictionary | Relations: `member_of` (flucloxacillin → penicillins), `interacts_with`, `renal_limit` (`{"below": 30}`) |
| `allergy_facts` | Allergen, reaction, criticality | `substance_text IS NULL` with `assertion = 'negated'` means "no known allergies" |
| `medication_facts` | Orders, administrations, reconciliation decisions, plan actions | Each `fact_kind` has its own status vocabulary (one CHECK) |
| `condition_facts` | Complaints, provisional, admission, past and discharge diagnoses | `role` and `clinical_status` |
| `observation_facts` | Vitals, results and device readings | `value_num` **and** `value_text` (results are sometimes numbers, sometimes text today). Primary key includes `effective_at`, ready for monthly partitions |
| `procedure_facts` | Procedures | Billing code kept for the leakage check |
| `order_facts` | Investigation requests, referrals, record requests | Open orders feed "pending" on discharge |
| `instruction_facts` | Diet, follow-up, general advice, red flags, nursing | |
| `contradiction_rules`, `findings` | Rule catalogue and detected problems | `dedupe_key` is the rule plus its sorted evidence event ids, so it survives a rebuild; a `fingerprint` change reopens the finding |

**Columns every fact table shares:**
- `source_event_id`: deleting the event deletes the fact.
- `source_claim_id`: required when the fact was extracted from a claim.
- `assertion`: `affirmed` or `negated`.
- `provenance`: `structured`, `extracted` or `manual`.
- `verification`: `unverified`, `verified` or `refuted`.
- `projector_version`, `effective_at`, `recorded_at`.

**Contradiction rules trust only facts that are structured, or that a person has verified.**

## 6. One definition of "current"

A fact is current when its source event is `approved`. Where facts replace each other, the newest one for the same key wins. Four views in `schema.sql` apply this rule:

| View | Key | Replaces today |
|---|---|---|
| `current_allergies` | every approved, non-refuted allergy fact | `Patient.allergies`, plus `allergy_record` scans in `claims.py`, `rules.py` and `context.py` |
| `current_medication_orders` | newest order per (visit, context, drug) | `get_state()` medicine replay (`timeline.py:177`), which treats only `stopped` as inactive and ignores superseded rows |
| `open_medication_plan_actions` | approved, `status = 'open'` | seed-only `plan_actions` reads in `claims.py:213` and `rules.py:287` |
| `latest_observations` | newest per (visit, category, label) | `latest_labs` in `get_state()` |

When a note is superseded, its facts drop out of these views immediately, with no extra writes. The verification checks this: superseding the round note clears the hold contradiction.

These are plain views. Materialising them is a later step, taken only if a measured page needs it. At 760k events they already answer per patient in milliseconds.

## 7. Concept dictionary

- `concepts` gives each drug, drug class, substance, lab, procedure, study, condition and specialty one id. It has a `norm_key` and optional `code_system` and `code` columns.
- `concept_aliases` maps other spellings to a concept, for example "penicillin" the allergen → the penicillins class.
- `concept_relations` holds the clinical knowledge that is in Python today:

| Today | Becomes |
|---|---|
| `rules.PENICILLIN_DRUGS` | `member_of` → `class_penicillins` |
| `rules.INTERACTION_PAIRS` | `interacts_with`, stored in both directions |
| Metformin with eGFR below 30 (R1) | `renal_limit` → `lab_egfr`, `{"below": 30}` |
| `discharge_form.NARCOTICS`, `HIGH_RISK` | `member_of` → `class_narcotics`, `class_high_risk` |
| `leakage.py` code maps (`PROCEDURE_CODES`, `STUDY_CODES` …) | `concepts.code_system = 'tariff'` |

Adding a drug class, interaction or renal limit then becomes a row, not a code change. The rules apply to any drug that has the relation.

## 8. Contradiction rules as SQL

Each rule is a view in [`queries.sql`](clinical-db/queries.sql). All rules return the same shape: rule, patient, visit, the two facts, and the evidence event ids. `rule_results` unions them all.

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
| Medicines at discharge | `discharge_medication_changes`: new, not continued, stopped, on hold, changed or continued, each compared with the home medicine | `_still_active()` and `discharge_form` (which uses a different stop rule) |
| Pending | `discharge_pending`: unreviewed results **plus open orders** | Only unreviewed labs; open investigation requests are missed |
| Follow-up, diet, red flags | `instruction_facts` | The `_FOLLOW_UP` regex; diet only by substring |

All sections are filtered by visit. This removes two problems: the cut to the 120 newest events (`context.py:199`), and the printed form reading every visit of the patient (`discharge_form.py:139`).

## 10. Write path and rebuild

**Projection happens in one place.**
- Events are created in exactly two places: `add_event()` (`services/timeline.py:107`) and the seed's `_event()` (`seed.py:60`). Every writer goes through one of them, including the 4 that write `med_order`, the 5 that write `lab_result`, and `approve_draft()`.
- A SQLAlchemy session `after_flush` hook projects each new `TimelineEvent` into notes, claims and facts in the same transaction. It re-projects an event whose payload changed in that same transaction.
- A status change needs no projection, because the views join the event's status.

**Projection rules** (the reference implementation is `tools/project_seed.py`):

| Event | Rows produced |
|---|---|
| Any note type | `notes`, plus one `note_claims` row per item in each claim section |
| Note `assessment`, `chief_complaint`, `previous_diagnosis`, `provisional_diagnosis` | `condition_facts`, linked to the claim |
| Payload `assertion = "no_known_allergies"` | Negated `allergy_facts` with no substance |
| `plan_actions[]` | `medication_facts`, `fact_kind = 'plan_action'` |
| `allergy_record` | `allergy_facts`: verified when `payload.verified` is true |
| `med_order` | `medication_facts`, `fact_kind = 'order'`, status mapped |
| `medication_administration`, `reconciliation_decision` | `medication_facts`, `administration` / `decision` |
| `lab_result`, `vitals`, `device_reading` | `observation_facts`: reference range parsed into low/high; numeric values go to `value_num` |
| `procedure` | `procedure_facts` |
| `investigation_request`, `referral`, `document_request` | `order_facts` |
| `registration` | Allergy and condition facts (replaces the patient JSON lists) |
| `result_review` (new) | Sets the observation's `review_status` |

**Rebuild.** A command replays events for one patient, or for all of them, in `occurred_at` order. It deletes their facts first. It runs on every projector version change, and it is the backfill for existing data. Three rules make a rebuild lossless:
- **Fact ids are stable**: a hash of the source event id, the fact table and the fact's position in that event. A rebuild gives every fact the same id, so `findings.fact_a_id` and `fact_b_id` still point at the right rows. `project_seed.py` does this; running it twice gives identical output.
- **Findings are keyed by evidence event ids**, not fact ids (section 8), so open, resolved and dismissed states survive.
- **A person's decision about a fact is an event**, not an edit of the fact. Confirming an extracted fact, refuting an allergy, or reviewing a result writes an event (`fact_review`, `result_review`), which the projector replays. Otherwise a rebuild would wipe `verification = 'refuted'`, which `current_allergies` relies on.

**Findings.** After projection, the findings writer runs `rule_results` for the patient touched (section 8).

## 11. Scale, in two phases

**Phase 1: one hospital (what the schema is now)**
- One PostgreSQL database with one tenant row.
- Row-level security is enabled and forced on all 16 tenant tables. Each request sets `SET LOCAL app.tenant_id` in `get_db()`. A request with no tenant sees nothing.
- Every index starts with `(tenant_id, patient_id, …)`, matching the per-patient pages. The main ones:

| Index | Serves |
|---|---|
| `timeline_events (tenant_id, patient_id, encounter_id, type, status, occurred_at DESC)` | Timeline and note lists per visit |
| `medication_facts (tenant_id, patient_id, encounter_id, fact_kind, drug_key, effective_at DESC)` | Current orders, hold rule, discharge medicines |
| `observation_facts (tenant_id, patient_id, encounter_id, category, label_key, effective_at DESC)` | Latest results, renal rule |
| `observation_facts (tenant_id, patient_id) WHERE review_status = 'unreviewed'` | Pending results |
| `order_facts (…) WHERE status IN ('requested','sent','overdue')` | Pending orders |
| `note_claims USING gin (search)` | Searching notes |
| `findings (tenant_id, patient_id, status, rule_code)` | Open problems per patient, dashboard |

**Phase 2: many hospitals**
- Hash-partition `timeline_events`, `note_claims` and the fact tables on `tenant_id`. No key changes, because `tenant_id` already leads every key.
- Range-partition `observation_facts` by month. Device readings will make it the largest table, and its key already includes `effective_at`.
- PgBouncer in transaction mode, which `SET LOCAL` supports. A read replica for dashboards and reports.
- A GIN index on `timeline_events.payload` only if a measured query needs one.
- One database per hospital is still possible for a hospital that requires it, with the same schema (decision C3).

## 12. Migration from today's SQLite

The facts layer needs PostgreSQL features: row-level security, generated `tsvector`, `xid8`, `DISTINCT ON`. PostgreSQL therefore comes first.

| Step | What happens | Safety net |
|---|---|---|
| M0 | PostgreSQL with Alembic; existing tables under one tenant; existing data copied from a **copy** of the SQLite file | Row counts and byte checks, as listed in 434116c section 16 |
| M1 | **Shadow write**: the projector fills notes, claims and facts; every reader stays as it is | A nightly comparison of `rule_results` against `rules.py` alerts and `claim_prep()` contradictions, i.e. `verify.sql` run on real data |
| M2 | Switch readers one at a time: contradictions → `findings`; F9 and the printed form → discharge views; `get_state()` → `current_*` views; dashboard | Each switch keeps the old function as the comparison until they agree |
| M3 | Remove `patients.allergies` and `problems` (a compatibility view serves the API meanwhile). Remove the Python phrase matchers **only after** the extraction step (C2) is live | Until then, a hold written only as text is caught by today's regex and not by the SQL rule, because only the seed writes structured `plan_actions` |
| M4 | Phase 2 partitioning, when a second hospital arrives | |

**Code that will change** (none of it changed yet):
- `db.py`: engine, Alembic, the session hook, and `SET LOCAL app.tenant_id`.
- `models.py`: models for the new tables.
- A new `services/facts/` package: the projector registry and the findings writer.
- `routes/labs.py`: review becomes a `result_review` event.
- `seed.py`: write the F10 `investigation_request` event that real approvals write. The seed omits it today, so the reference projector adds a migration event `evt_mig_inv_seed_renal`.
- Readers switched in M2: `claims.py`, `rules.py`, `cached/f09_discharge.py`, `discharge_form.py`, `timeline.get_state()`, `routes/hospital.py`.

**Carried over from 434116c** (author: NEHANITHA SUGUMARAN), still required:
- text ids
- consent invariants for audio intakes (434116c section 6.1)
- MRN allocation with a savepoint and bounded retry
- deferrable foreign keys, so the demo reset keeps working
- blank name or sex returning 422
- relative file paths and the containment check
- append-only audit in production
- production deletion protection
- the SQLite-copy-only migration rule

**434116c's 25 tables in this design:**

| 434116c table | Here |
|---|---|
| `timeline_events`, `drafts`, `encounters`, `documents`, `users` | Kept: `tenant_id`, `jsonb`, `timestamptz`; events also become write-once |
| `patients` | Changed: allergy and problem lists become facts |
| `consultation_notes` | Replaced by `notes`, which covers every note type, not only OPD |
| `deployment_info` | Replaced by `tenants.environment` |
| `intake_captures`, `transcription_jobs`, `audit_entries`, `llm_calls` | Kept as 434116c designed them, plus `tenant_id` |
| `alerts`, `f06_reconciliation_decisions` | Kept until decision C1 (may merge into `findings`) |
| `tasks`, `document_requests`, `investigation_requests`, `referrals`, `bill_line_items`, `claim_reviews`, `credit_account`, `credit_ledger`, `tariff_items`, `integration_syncs`, `outbound_messages` | Kept, plus `tenant_id`; `outbound_messages.payload` stays `json` |

`schema.sql` defines the core, notes, facts, concepts and findings tables. The operational tables above keep their current columns and gain the section 4 conventions; their DDL follows in M0.

## 13. Verification results

Run on 2026-12-07 on a throw-away `postgres:18` container (PostgreSQL 18.7). Steps to reproduce:

1. `oracle.py` seeds a new SQLite database (never `backend/medibytes.db`) and records what today's code returns.
2. `project_seed.py` projects the seeded rows into facts.
3. Load `schema.sql`, `queries.sql` and the projected rows.
4. Run `verify.sql`.

**`verify.sql`: 24 of 24 checks pass.**

| Check | Today's code | SQL result |
|---|---|---|
| Allergy contradiction | `contradiction_allergy` / R5: `evt_seed_allergy`, `evt_seed_nursing_contradiction` | Same |
| Hold contradiction | `contradiction_plan_metformin` / R6: `evt_seed_round`, `evt_seed_med_metformin` | Same |
| Allergy vs order | R2: `evt_seed_med_flucloxacillin` | Same, **and** cites the allergy record (intended) |
| Interaction | R4: warfarin + ibuprofen | Same |
| Renal limit | R1: metformin + eGFR 22 | Same |
| Unreviewed abnormal | R3: creatinine | Same |
| Active medicines | `get_state()`: Amlodipine, Flucloxacillin, Ibuprofen, Metformin, Warfarin | Same |
| Home medicines | `get_state()`: Amlodipine, Atorvastatin, Ibuprofen, Metformin, Warfarin | Same |
| Discharge medicines | not computed today | Flucloxacillin new, Atorvastatin not continued, 4 continued |
| Pending | F9: creatinine only | Creatinine, **plus** renal ultrasound (open) and pre-authorisation letter (overdue) |
| Diagnoses | 3 strings repeated across notes | 3, de-duplicated |
| Search "hold metformin" | n/a | Consult and round notes |
| Editing a committed event | allowed today | Refused |
| Superseding the round note | n/a | The note row follows, and the hold contradiction clears |
| Creating transaction fills in the payload | n/a | Allowed, also inside a savepoint |
| Demo reset delete order (documents before events, patients before findings) | Works on SQLite | Passes with deferred keys; immediate checks would refuse it |
| Row-level security, as a non-superuser role | n/a | Another tenant: 0 rows. No tenant: 0 rows. Own tenant: 38 events |

**`scale_check.sql`.** The seeded patient was cloned 20,000 times: 760,038 events, 920,046 facts and 340,017 claims. Timings on one cloned patient (run before the foreign keys were made deferrable, which does not change reads):

| Query | Time |
|---|---|
| All six rules (`rule_results`) | 29–35 ms |
| Discharge medicine changes | 11 ms. The first version took 3.3 s, because its `FULL JOIN` stopped the patient filter reaching the index; rewritten as one grouped pass |
| Discharge pending | 3 ms |
| Claim full-text search | 2 ms |

**Not verified:**
- Real patient data. The checks use one seeded patient and its clones.
- An application-side projector or session hook. `project_seed.py` is a reference script, not app code.
- Extraction from free-text claims (not built).
- Notes where a plan or allergy statement exists only as text. The seed has the structured fields, so the 6-of-6 match does not show how the rules behave on text-only notes.
- Concurrency, partitioning and replicas (phase 2).
- The operational tables' DDL.

## 14. Open decisions for the team lead

| # | Decision | Why it matters | Proposed |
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
| C10 | Final list of encounter kinds | The recent OPD bed-day fix showed that kinds matter for billing | OPD, IPD, ICU, DAYCARE, ER |
