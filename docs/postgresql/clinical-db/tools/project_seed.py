"""Reference projector: seeded SQLite rows (rows.json) -> INSERT SQL for the clinical schema.

It follows the mapping table in the design doc (section 10). Usage:
  python project_seed.py rows.json > load.sql
"""
import hashlib
import json
import re
import sys

TENANT = "demo_hospital"
VERSION = 1
NOTE_TYPES = {"consult_note", "admission_note", "round_note", "progress_note", "nurse_progress_note",
              "nursing_note", "discharge_summary", "referral"}
NOTE_FEATURE = {"consult_note": "F1", "admission_note": "F2", "round_note": "F3", "progress_note": "F4"}
CLAIM_SECTIONS = ("chief_complaint", "chief_complaints", "assessment", "plan", "note_claims", "subjective",
                  "objective", "history_of_present_illness", "previous_diagnosis", "provisional_diagnosis", "follow_up")
CONDITION_ROLE = {("consult_note", "assessment"): "provisional", ("admission_note", "assessment"): "admission",
                  ("consult_note", "chief_complaint"): "chief_complaint", ("admission_note", "chief_complaint"): "chief_complaint",
                  ("consult_note", "previous_diagnosis"): "past", ("admission_note", "provisional_diagnosis"): "provisional"}
ORDER_STATUS = {"active": "active", "on_hold": "on_hold", "held": "on_hold", "stopped": "stopped", "discontinued": "stopped"}
DEVICE_CATEGORY = {"vitals": "vital"}
VITAL_KEYS = {"temperature_c": ("Temperature", "°C"), "heart_rate": ("Heart rate", "bpm"), "systolic": ("Systolic BP", "mmHg"),
              "diastolic": ("Diastolic BP", "mmHg"), "respiratory_rate": ("Respiratory rate", "/min"), "spo2": ("SpO2", "%")}
# Concept dictionary seed for the demo (the real one is loaded from rules.py / leakage.py maps).
CONCEPTS = [
    ("drug_metformin", "drug", "Metformin"), ("drug_amlodipine", "drug", "Amlodipine"), ("drug_ibuprofen", "drug", "Ibuprofen"),
    ("drug_warfarin", "drug", "Warfarin"), ("drug_atorvastatin", "drug", "Atorvastatin"), ("drug_flucloxacillin", "drug", "Flucloxacillin"),
    ("drug_amoxicillin", "drug", "Amoxicillin"), ("class_penicillins", "drug_class", "Penicillins"), ("lab_egfr", "lab", "eGFR"),
]
ALIASES = [("penicillin", "substance", "class_penicillins"), ("penicillin", "drug_class", "class_penicillins")]
RELATIONS = [
    ("drug_flucloxacillin", "member_of", "class_penicillins", {}), ("drug_amoxicillin", "member_of", "class_penicillins", {}),
    ("drug_warfarin", "interacts_with", "drug_ibuprofen", {}), ("drug_ibuprofen", "interacts_with", "drug_warfarin", {}),
    ("drug_metformin", "renal_limit", "lab_egfr", {"below": 30}),
]


def norm(text):
    return re.sub(r"[.;,:]+$", "", re.sub(r"\s+", " ", str(text).strip())).lower()


CONCEPT_BY_KEY = {(kind, norm(display)): cid for cid, kind, display in CONCEPTS}
CONCEPT_BY_KEY.update({(kind, key): cid for key, kind, cid in ALIASES})


def concept(kind, text):
    return CONCEPT_BY_KEY.get((kind, norm(text))) if text else None


def q(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "ARRAY[" + ",".join(q(v) for v in value) + "]::text[]" if value else "'{}'"
    if isinstance(value, dict):
        return q(json.dumps(value)) + "::jsonb"
    return "'" + str(value).replace("'", "''") + "'"


def ts(value):
    return None if not value else str(value).replace(" ", "T")[:19] + "+05:30"  # stored naive IST today


def insert(table, row):
    return f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(q(v) for v in row.values())});"


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def ref_range(text):
    text = (text or "").strip()
    if m := re.fullmatch(r"([\d.]+)\s*-\s*([\d.]+)", text):
        return float(m[1]), float(m[2])
    if m := re.fullmatch(r">\s*([\d.]+)", text):
        return float(m[1]), None
    if m := re.fullmatch(r"<\s*([\d.]+)", text):
        return None, float(m[1])
    return None, None


def main(path):
    rows = json.load(open(path, encoding="utf-8"))
    out = ["BEGIN;", f"SET LOCAL app.tenant_id = '{TENANT}';"]
    out.append(insert("tenants", {"id": TENANT, "name": "Demo hospital", "environment": "demo"}))
    out += [insert("concepts", {"id": c, "kind": k, "display": d, "norm_key": norm(d)}) for c, k, d in CONCEPTS]
    out += [insert("concept_aliases", {"norm_key": n, "kind": k, "concept_id": c}) for n, k, c in ALIASES]
    out += [insert("concept_relations", {"concept_id": a, "relation": r, "target_concept_id": b, "detail": d}) for a, r, b, d in RELATIONS]
    for p in rows["patients"]:
        out.append(insert("patients", {"tenant_id": TENANT, "id": p["id"], "mrn": p["mrn"], "name": p["name"], "age": p["age"],
                                       "sex": p["sex"], "weight_kg": p["weight_kg"], "height_cm": p["height_cm"], "code_status": p["code_status"]}))
    for e in rows["encounters"]:
        out.append(insert("encounters", {"tenant_id": TENANT, "id": e["id"], "patient_id": e["patient_id"], "kind": e["kind"],
                                         "ward": e["ward"], "bed": e["bed"], "attending_name": e["attending"],
                                         "admitted_at": ts(e["admitted_at"]), "discharged_at": ts(e["discharged_at"]), "status": e["status"]}))

    # Migration gap: the seed writes this investigation request without its F10 event.
    events = list(rows["events"])
    events.append({"id": "evt_mig_inv_seed_renal", "patient_id": "pat_ravi", "encounter_id": "enc_ipd_1", "type": "investigation_request",
                   "subtype": "f10", "title": "Renal ultrasound with Doppler", "body_text": None, "source": "migration",
                   "author_type": "system", "author_name": "Migration", "status": "approved", "confidence": None,
                   "supersedes_event_id": None, "occurred_at": "2026-10-20 07:30:00",
                   "payload": {"request_id": "inv_seed_renal", "request_type": "imaging", "study": "Renal ultrasound with Doppler",
                               "priority": "routine", "status": "approved"}})
    events.sort(key=lambda e: str(e["occurred_at"]))

    facts = {t: [] for t in ("allergy_facts", "medication_facts", "condition_facts", "observation_facts", "procedure_facts", "order_facts")}
    notes, claims = [], []
    counter = {}

    def fact(table, event, **cols):
        # Stable id: the same event, table and position always give the same id, so a rebuild keeps
        # fact ids (and anything that refers to them) unchanged.
        key = (event["id"], table)
        counter[key] = counter.get(key, -1) + 1
        fact_id = "fct_" + hashlib.sha1(f"{event['id']}|{table}|{counter[key]}".encode()).hexdigest()[:32]
        base = {"tenant_id": TENANT, "id": fact_id, "patient_id": event["patient_id"],
                "encounter_id": event["encounter_id"], "source_event_id": event["id"], "provenance": "structured",
                "projector_version": VERSION, "effective_at": ts(event["occurred_at"])}
        facts[table].append({**base, **cols})

    for e in events:
        p, kind = e["payload"] or {}, e["type"]
        out.append(insert("timeline_events", {
            "tenant_id": TENANT, "id": e["id"], "patient_id": e["patient_id"], "encounter_id": e["encounter_id"], "type": kind,
            "subtype": e["subtype"], "title": e["title"], "body_text": e["body_text"], "payload": p, "source": e["source"],
            "author_type": e["author_type"] if e["author_type"] in ("human", "model", "system", "device", "integration") else "system",
            "author_name": e["author_name"], "status": e["status"], "confidence": e["confidence"],
            "supersedes_event_id": e["supersedes_event_id"], "occurred_at": ts(e["occurred_at"])}))

        if kind in NOTE_TYPES:
            notes.append({"tenant_id": TENANT, "event_id": e["id"], "patient_id": e["patient_id"], "encounter_id": e["encounter_id"],
                          "event_status": e["status"], "note_type": kind, "feature": NOTE_FEATURE.get(kind),
                          "format": p.get("format") or "legacy", "signed_by_name": e.get("approved_by") or e["author_name"],
                          "signed_at": ts(e["occurred_at"])})
            for section in CLAIM_SECTIONS:
                items = p.get(section)
                items = [items] if isinstance(items, (str, dict)) else (items or [])
                for i, item in enumerate(items):
                    text = item.get("text") if isinstance(item, dict) else item
                    if not text:
                        continue
                    claim_id = f"clm_{e['id'][4:]}_{section}_{i}"
                    claims.append({"tenant_id": TENANT, "id": claim_id, "note_event_id": e["id"], "patient_id": e["patient_id"],
                                   "section": section, "ordinal": i, "text": text, "origin": "record",
                                   "source_event_ids": (item.get("source_event_ids") if isinstance(item, dict) else None) or []})
                    if role := CONDITION_ROLE.get((kind, section)):
                        fact("condition_facts", e, source_claim_id=claim_id, condition_text=text, role=role)
            for action in p.get("plan_actions") or []:
                fact("medication_facts", e, fact_kind="plan_action", drug_text=action["drug"],
                     drug_concept_id=concept("drug", action["drug"]), action=action["action"],
                     status={"open": "open", "done": "done"}.get(action.get("status"), "open"), due_at=ts(action.get("due_at")))

        if p.get("assertion") == "no_known_allergies":
            fact("allergy_facts", e, assertion="negated", verification="unverified")
        if kind == "allergy_record":
            fact("allergy_facts", e, substance_text=p["substance"], reaction=p.get("reaction"),
                 substance_concept_id=concept("substance", p["substance"]) or concept("drug", p["substance"]),
                 verification="verified" if p.get("verified") else "unverified")
        elif kind == "med_order":
            fact("medication_facts", e, fact_kind="order", drug_text=p["drug"], drug_concept_id=concept("drug", p["drug"]),
                 dose=p.get("dose"), route=p.get("route"), frequency=p.get("frequency"), indication=p.get("indication"),
                 context=p.get("kind") or "inpatient", status=ORDER_STATUS[p.get("status", "active")])
        elif kind == "lab_result":
            low, high = ref_range(p.get("reference_range"))
            fact("observation_facts", e, category="lab", label=p["name"], code_concept_id=concept("lab", p["name"]),
                 value_num=number(p.get("value")), value_text=None if number(p.get("value")) is not None else str(p.get("value")),
                 unit=p.get("unit"), ref_low=low, ref_high=high, ref_text=p.get("reference_range"), flag=p.get("flag") or "unknown",
                 review_status=p.get("review_status") or "unreviewed", effective_at=ts(p.get("collected_at") or e["occurred_at"]))
        elif kind == "vitals":
            for key, (label, unit) in VITAL_KEYS.items():
                if p.get(key) is not None:
                    fact("observation_facts", e, category="vital", label=label, value_num=p[key], unit=unit,
                         effective_at=ts(p.get("recorded_at") or e["occurred_at"]))
        elif kind == "nursing_note" and p.get("temperature_c") is not None:
            fact("observation_facts", e, category="vital", label="Temperature", value_num=p["temperature_c"], unit="°C")
        elif kind == "device_reading":
            value = p.get("value")
            fact("observation_facts", e, category=DEVICE_CATEGORY.get(p["category"], p["category"]), label=p["label"],
                 value_num=number(value), value_text=None if number(value) is not None else value, unit=p.get("unit") or None,
                 flag=p.get("flag") or "unknown", device=p.get("device"), effective_at=ts(p.get("recorded_at") or e["occurred_at"]))
        elif kind == "procedure":
            fact("procedure_facts", e, procedure_text=p.get("procedure") or e["title"], billing_code=p.get("code"),
                 performed_by=p.get("performed_by"))
        elif kind == "investigation_request":
            fact("order_facts", e, order_kind="investigation", target_text=p["study"], priority=p.get("priority"),
                 status={"approved": "requested", "requested": "requested", "sent": "sent"}.get(p.get("status"), "requested"),
                 request_ref=p.get("request_id"))
        elif kind == "document_request":
            for record in p.get("records") or []:
                fact("order_facts", e, order_kind="record_request", target_text=record,
                     status="overdue" if p.get("status") == "overdue" else "requested", request_ref=p.get("request_id"))

    out += [insert("notes", n) for n in notes]
    out += [insert("note_claims", c) for c in claims]
    for table, rows_ in facts.items():
        out += [insert(table, r) for r in rows_]
    out.append("COMMIT;")
    print("\n".join(out))
    print(f"-- events={len(events)} notes={len(notes)} claims={len(claims)} " +
          " ".join(f"{t}={len(r)}" for t, r in facts.items()), file=sys.stderr)


main(sys.argv[1])
