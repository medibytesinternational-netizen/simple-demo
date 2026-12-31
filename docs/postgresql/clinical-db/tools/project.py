"""Reference projector: rows of today's SQLite tables -> INSERT SQL for the PostgreSQL schema.

Two inputs:
  python project.py rows.json > load.sql
      One database (oracle.py output): tenant demo_hospital.
  python project.py --capture capture.json > load.sql
      Every row the backend test suite wrote (capture_plugin.py output), one tenant per test,
      one transaction per tenant, so a row the schema refuses names its test.

What it does, in the order the design doc describes (section 10):
  * copies the operational tables (tasks, requests, billing, audit ...) with tenant keys;
  * stores every event, then turns it into notes, claims and facts through REGISTRY: every event
    type the code writes is listed there, as a note type, as a fact handler, or as record-only.
    An event type missing from REGISTRY stops the run (tools/coverage.py checks the code too).
"""
import hashlib
import json
import re
import sys

TENANT = "demo_hospital"
VERSION = 1

# ─────────────────────────────────────────────────────────────── vocabulary
NOTE_TYPES = {
    "consult_note": "F1", "admission_note": "F2", "round_note": "F3", "progress_note": "F4",
    "nurse_progress_note": "F4", "nursing_note": None, "reconciliation": "F6", "icu_flow_sheet": "F7",
    "discharge_summary": "F9", "investigation_request": "F10", "referral": "F11", "claim_review": "F12",
    "revenue_review": "F13", "referral_consult": "F11", "document_review": "F8", "note": None,
}
# Recorded only: another table holds the state, or the event is a file or a raw input.
RECORD_ONLY = {
    "transcript": "the recording's text; note claims cite its segment ids",
    "admission": "a visit change; encounters holds the visit",
    "referral_update": "a status change; referrals holds the status",
    "task_completed": "tasks holds the task and its completion",
    "billing": "bill_line_items holds the lines",
    "discharge_report": "a generated print file; documents holds it",
    "progress_report": "a generated print file; documents holds it",
    "investigation_request_form": "an older app's printed request form; investigation_requests holds the request",
    "result_review": "a write-once clinician review of a laboratory result",
}
# Payload keys that are layout or bookkeeping, not something the note says.
SKIP_KEYS = {"header", "report", "not_documented", "needs_review", "source_event_ids", "evidence_event_ids",
             "source_segment_ids", "draft_id", "format", "signed_by", "signed_at", "role", "segments", "plan_actions",
             "medications", "orders", "allergies_to_verify", "proposed_tasks", "entries", "discrepancies",
             "shift_window", "request_id", "referral_id", "document_id", "assertion", "heading"}
# Top-level keys whose plain-string value is note text (other plain strings are fields: specialty, urgency ...).
TEXT_KEYS = {"chief_complaint", "chief_complaints", "assessment", "plan", "note_claims", "subjective", "objective",
             "history_of_present_illness", "hpi", "previous_diagnosis", "provisional_diagnosis", "follow_up", "summary",
             "response_summary", "question", "history", "indication", "diagnosis", "exam", "notes", "red_flags",
             "pending_results", "sections", "fields", "gaps", "findings"}
CONDITION_ROLE = {
    ("consult_note", "assessment"): "provisional", ("admission_note", "assessment"): "admission",
    ("consult_note", "chief_complaint"): "chief_complaint", ("consult_note", "chief_complaints"): "chief_complaint",
    ("admission_note", "chief_complaint"): "chief_complaint", ("consult_note", "previous_diagnosis"): "past",
    ("admission_note", "provisional_diagnosis"): "provisional",
    ("discharge_summary", "sections:Admission diagnosis"): "admission",
    ("discharge_summary", "sections:Discharge diagnosis"): "discharge",
}
INSTRUCTION_KIND = {("discharge_summary", "follow_up"): "follow_up", ("discharge_summary", "red_flags"): "red_flag",
                    ("consult_note", "follow_up"): "follow_up"}
ORDER_STATUS = {"active": "active", "on_hold": "on_hold", "held": "on_hold", "stopped": "stopped", "discontinued": "stopped"}
DISCHARGE_MED = {"continue": ("continue", "active"), "new": ("start", "active"), "start": ("start", "active"),
                 "change": ("change", "active"), "hold": ("hold", "on_hold"), "stop": ("stop", "stopped")}
ENCOUNTER_KIND = {"inpatient": "IPD", "daycare": "DAYCARE"}
VITAL_KEYS = {"temperature_c": ("Temperature", "°C"), "heart_rate": ("Heart rate", "bpm"), "systolic": ("Systolic BP", "mmHg"),
              "diastolic": ("Diastolic BP", "mmHg"), "respiratory_rate": ("Respiratory rate", "/min"), "spo2": ("SpO2", "%")}
ARRAY_COLS = {"evidence_event_ids", "documentation_event_ids", "source_event_ids", "source_segment_ids", "created_from_event_ids"}
BYTEA_COLS = {"prev_hash", "row_hash"}                       # the audit hash chain
JSON_COLS = {("outbound_messages", "payload")}           # json, not jsonb: exact bytes
OPERATIONAL = ["tasks", "alerts", "investigation_requests", "referrals", "document_requests", "f06_reconciliation_decisions",
               "tariff_items", "bill_line_items", "claim_reviews", "credit_account", "credit_ledger", "llm_calls",
               "audit_entries", "integration_syncs", "outbound_messages"]
FACT_TABLES = ("allergy_facts", "medication_facts", "condition_facts", "observation_facts", "procedure_facts",
               "order_facts", "instruction_facts", "consent_facts")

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
    return re.sub(r"\s+", " ", str(text).strip()).rstrip(".;,:").lower()


CONCEPT_BY_KEY = {(kind, norm(display)): cid for cid, kind, display in CONCEPTS}
CONCEPT_BY_KEY.update({(kind, key): cid for key, kind, cid in ALIASES})


def concept(kind, text):
    return CONCEPT_BY_KEY.get((kind, norm(text))) if text else None


# ─────────────────────────────────────────────────────────────── SQL literals
def q(value, col=None, table=None):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "'\\x" + bytes(value).hex() + "'::bytea"
    if col in BYTEA_COLS and isinstance(value, str) and value.startswith("\\x"):  # hex written by oracle.py / capture_plugin.py
        return "'" + value + "'::bytea"
    if col in ARRAY_COLS:
        return "ARRAY[" + ",".join(q(v) for v in value) + "]::text[]" if value else "'{}'"
    if isinstance(value, (list, dict)):
        return q(json.dumps(value)) + ("::json" if (table, col) in JSON_COLS else "::jsonb")
    return "'" + str(value).replace("'", "''") + "'"


def ts(value):
    return None if not value else str(value).replace(" ", "T")[:19] + "+05:30"  # stored naive IST today (decision C4)


def insert(table, row):
    return f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(q(v, c, table) for c, v in row.items())});"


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


def relative_path(path):
    """Stored files: absolute paths today, relative to the uploads folder here (434116c rule)."""
    if not path:
        return None
    path = str(path).replace("\\", "/")
    return path.split("/uploads/", 1)[1] if "/uploads/" in path else path.lstrip("/")


def copy_row(table, row, tenant):
    out = {"tenant_id": tenant}
    for col, value in row.items():
        if col == "tenant_id":
            continue
        if col.endswith("_at"):
            value = ts(value)
        out[col] = value
    return out


# ─────────────────────────────────────────────────────────────── claims
def claim_items(payload):
    """(section, ordinal, item, text) for everything a note says. A claim is a dict with text (or a
    description / explanation in F12 / F13), or a plain string in a list or under a text key."""
    counters = {}

    def emit(section, item, text):
        if isinstance(text, str) and text.strip():
            counters[section] = counters.get(section, -1) + 1
            yield section, counters[section], item, text.strip()

    def walk(value, section, top):
        if isinstance(value, dict):
            text = next((value[k] for k in ("text", "description", "explanation") if isinstance(value.get(k), str)), None)
            if text is not None:
                yield from emit(section, value, text)
                return
            if "name" in value and "value" in value:          # a field read from a document
                yield from emit(section, value, f"{value['name']}: {value['value']}")
                return
            if isinstance(value.get("heading"), str):
                section = f"{section}:{value['heading']}"
            for key, sub in value.items():
                if key not in SKIP_KEYS:
                    yield from walk(sub, key if top else section, False)
        elif isinstance(value, list):
            for sub in value:
                if isinstance(sub, str):
                    yield from emit(section, sub, sub)
                else:
                    yield from walk(sub, section, False)
        elif isinstance(value, str) and section.split(":")[0].split(".")[0] in TEXT_KEYS:
            yield from emit(section, value, value)

    yield from walk(payload, "", True)


# ─────────────────────────────────────────────────────────────── one tenant's rows
def project_world(world, tenant, stats):
    out = [f"SET LOCAL app.tenant_id = '{tenant}';",
           insert("tenants", {"id": tenant, "name": f"Hospital {tenant}", "environment": "demo"})]
    default_users = [
        ("u_meera", "Dr. Meera Shah", "doctor", True),
        ("u_arjun", "Dr. Arjun Rao", "senior_doctor", True),
        ("u_kiran", "Dr. Kiran Patel", "junior_doctor", True),
        ("u_anita", "Nurse Anita Rao", "nurse", True),
        ("sys_hms", "Hospital system link", "integration", False),
    ]
    source_users = {u.get("id"): u for u in world.get("users", []) if u}
    for user_id, name, role, is_person in default_users:
        user = source_users.get(user_id, {})
        out.append(insert("users", {"tenant_id": tenant, "id": user_id,
                                     "display_name": user.get("display_name") or name,
                                     "role": user.get("role") or role,
                                     "is_person": user.get("is_person", is_person),
                                     "email": user.get("email"), "password_hash": user.get("password_hash"),
                                     "is_active": user.get("is_active", True)}))
    patients = {p["id"]: p for p in world.get("patients", []) if p}
    drafts = {d["id"]: d for d in world.get("drafts", []) if d}

    for p in patients.values():
        out.append(insert("patients", {"tenant_id": tenant, "id": p["id"], "mrn": p["mrn"], "name": p["name"], "age": p["age"],
                                       "sex": p["sex"], "allergies": p.get("allergies") or [], "problems": p.get("problems") or [],
                                       "weight_kg": p.get("weight_kg"), "height_cm": p.get("height_cm"),
                                       "code_status": p.get("code_status") or "Full code", "created_at": ts(p.get("created_at"))}))
    for e in world.get("encounters", []):
        kind = ENCOUNTER_KIND.get(str(e["kind"]).lower(), str(e["kind"]).upper())
        out.append(insert("encounters", {"tenant_id": tenant, "id": e["id"], "patient_id": e["patient_id"], "kind": kind,
                                         "ward": e.get("ward"), "bed": e.get("bed"), "attending": e.get("attending"),
                                         "attending_name": e.get("attending"),
                                         "admitted_at": ts(e.get("admitted_at")), "discharged_at": ts(e.get("discharged_at")),
                                         "status": e.get("status") or "active"}))
    for capture in world.get("intake_captures", []):
        row = copy_row("intake_captures", capture, tenant)
        out.append(insert("intake_captures", row))
    intake_ids = {c.get("id") for c in world.get("intake_captures", []) if c}
    for stored in world.get("stored_files", []):
        if stored.get("storage") == "object":
            continue  # an encrypted object is bound to its own hospital and holds no bytes here: a projection carries database files only
        row = copy_row("stored_files", stored, tenant)
        if not row.get("created_at"):
            row.pop("created_at", None)  # a file read from disk has no date; the column default applies
        out.append(insert("stored_files", row))
    for d in world.get("documents", []):
        out.append(insert("documents", {**copy_row("documents", d, tenant), "path": relative_path(d.get("path"))}))
    for d in drafts.values():
        out.append(insert("drafts", {**copy_row("drafts", d, tenant), "schema_version": d.get("schema_version") or "v1",
                                     "prompt_version": d.get("prompt_version") or "v1",
                                     "evidence_event_ids": d.get("evidence_event_ids") or [],
                                     "created_from_event_ids": d.get("created_from_event_ids") or []}))
    for table in OPERATIONAL:
        for row in world.get(table, []):
            out.append(insert(table, copy_row(table, row, tenant)))
    for job in world.get("transcription_jobs", []):
        row = copy_row("transcription_jobs", job, tenant)
        if str(job.get("patient_id", "")).startswith("intake:"):
            # Before registration the code stores patient_id 'intake:<id>'; here the capture is its own row.
            intake_id = job["patient_id"].split(":", 1)[1]
            row.update(patient_id=None, encounter_id=None, intake_id=intake_id)
            if intake_id not in intake_ids:
                out.append(insert("intake_captures", {"tenant_id": tenant, "id": intake_id, "kind": "audio", "filename": job["upload_filename"],
                                                      "mime": job["content_type"], "status": "used", "audio_id": job["audio_id"],
                                                      "consent_by": job["submitted_by"], "consent_at": ts(job.get("created_at"))}))
        out.append(insert("transcription_jobs", row))

    # Events: today's lists on the patient row become a migration event, so they turn into facts too.
    events = [e for e in world.get("events", []) if e]
    for p in patients.values():
        if p.get("allergies") or p.get("problems"):
            events.append({"id": f"evt_mig_lists_{p['id']}"[:64], "patient_id": p["id"], "encounter_id": None,
                           "type": "patient_lists_import", "subtype": None, "title": "Allergy and problem lists (migrated)",
                           "body_text": None, "source": "migration", "author_type": "system", "author_name": "Migration",
                           "status": "approved", "confidence": None, "supersedes_event_id": None,
                           "occurred_at": p.get("created_at") or "2026-01-01 00:00:00",
                           "payload": {"allergies": p.get("allergies") or [], "problems": p.get("problems") or []}})
    events.sort(key=lambda e: (str(e["occurred_at"]), e["id"]))

    facts = {t: [] for t in FACT_TABLES}
    notes, claims, counter, used_drafts = [], [], {}, set()

    def fact(table, event, **cols):
        # Stable id: same event, table and position give the same id, so a rebuild keeps fact ids.
        key = (event["id"], table)
        counter[key] = counter.get(key, -1) + 1
        fact_id = "fct_" + hashlib.sha1(f"{event['id']}|{table}|{counter[key]}".encode(), usedforsecurity=False).hexdigest()[:32]
        base = {"tenant_id": tenant, "id": fact_id, "patient_id": event["patient_id"], "encounter_id": event["encounter_id"],
                "source_event_id": event["id"], "provenance": "structured", "projector_version": VERSION,
                "effective_at": ts(event["occurred_at"])}
        facts[table].append({**base, **cols})

    def allergy_text(e, text, verification="unverified"):
        # "Penicillin - rash" or "Penicillin — rash": substance, then reaction.
        substance, reaction = (re.split(r"\s[-–—]\s", str(text), maxsplit=1) + [""])[:2]
        fact("allergy_facts", e, substance_text=substance.strip(), reaction=reaction.strip() or None, verification=verification,
             substance_concept_id=concept("substance", substance) or concept("drug", substance))

    for e in events:
        kind = e["type"]
        if e["status"] not in ("approved", "superseded"):
            stats["skipped_unsigned"] = stats.get("skipped_unsigned", 0) + 1   # only test fixtures write these
            continue
        if kind not in REGISTRY:
            raise SystemExit(f"event type {kind!r} is not in REGISTRY ({e['id']})")
        stats.setdefault("types", {}).setdefault(kind, 0)
        stats["types"][kind] += 1
        p = e["payload"] or {}
        out.append(insert("timeline_events", {
            "tenant_id": tenant, "id": e["id"], "patient_id": e["patient_id"], "encounter_id": e["encounter_id"], "type": kind,
            "subtype": e.get("subtype"), "title": e["title"], "body_text": e.get("body_text"), "payload": p, "source": e.get("source") or "unknown",
            "author_type": e["author_type"] if e["author_type"] in ("human", "model", "system", "device", "integration") else "system",
            "author_name": e.get("author_name") or "System", "status": e["status"], "confidence": e.get("confidence"),
            "supersedes_event_id": e.get("supersedes_event_id"), "document_id": e.get("document_id"),
            "occurred_at": ts(e["occurred_at"]), "approved_by": e.get("approved_by"),
            "approved_by_name": e.get("approved_by"), "approved_at": ts(e.get("approved_at"))}))

        claim_of = {}
        if kind in NOTE_TYPES:
            draft_id = p.get("draft_id")
            ok_draft = draft_id in drafts and drafts[draft_id]["patient_id"] == e["patient_id"] and draft_id not in used_drafts
            used_drafts.add(draft_id) if ok_draft else None
            notes.append({"tenant_id": tenant, "event_id": e["id"], "patient_id": e["patient_id"], "encounter_id": e["encounter_id"],
                          "event_status": e["status"], "note_type": kind, "feature": NOTE_TYPES[kind],
                          "format": p.get("format") or "legacy", "signed_by_name": e.get("approved_by") or e["author_name"],
                          "signed_at": ts(e["occurred_at"]), "draft_id": draft_id if ok_draft else None})
            for section, ordinal, item, text in claim_items(p):
                claim_id = "clm_" + hashlib.sha1(f"{e['id']}|{section}|{ordinal}".encode(), usedforsecurity=False).hexdigest()[:28]
                is_dict = isinstance(item, dict)
                claims.append({"tenant_id": tenant, "id": claim_id, "note_event_id": e["id"], "patient_id": e["patient_id"],
                               "section": section, "ordinal": ordinal, "text": text,
                               "origin": (item.get("origin") if is_dict else None) or "record",
                               "human_authored": bool(is_dict and item.get("human_authored")),
                               "confidence": item.get("confidence") if is_dict and isinstance(item.get("confidence"), (int, float)) else None,
                               "source_event_ids": [x for x in (item.get("source_event_ids") or []) if x] if is_dict else [],
                               "source_segment_ids": [x for x in (item.get("source_segment_ids") or []) if x] if is_dict else []})
                claim_of.setdefault(section, []).append((claim_id, text))
                if role := CONDITION_ROLE.get((kind, section)):
                    fact("condition_facts", e, source_claim_id=claim_id, condition_text=text, role=role)
                if instruction := INSTRUCTION_KIND.get((kind, section)):
                    fact("instruction_facts", e, source_claim_id=claim_id, kind=instruction, text=text)
        handler = REGISTRY[kind]
        if callable(handler):
            try:
                handler(e, p, fact, allergy_text)
            except KeyError as missing:
                # The event stays in the record; it just has no typed fields to project. Reported, never guessed.
                stats.setdefault("missing_typed_field", {}).setdefault(f"{kind}.{missing.args[0]}", 0)
                stats["missing_typed_field"][f"{kind}.{missing.args[0]}"] += 1

    out += [insert("notes", n) for n in notes]
    out += [insert("note_claims", c) for c in claims]
    for table, rows_ in facts.items():
        out += [insert(table, r) for r in rows_]
        stats.setdefault("facts", {}).setdefault(table, 0)
        stats["facts"][table] += len(rows_)
    stats["notes"] = stats.get("notes", 0) + len(notes)
    stats["claims"] = stats.get("claims", 0) + len(claims)
    return out


# ─────────────────────────────────────────────────────────────── fact handlers, one per event type
def _common(e, p, fact, allergy_text):
    """Facts any note may carry as typed fields."""
    if p.get("assertion") == "no_known_allergies":
        fact("allergy_facts", e, assertion="negated")
    for action in p.get("plan_actions") or []:
        fact("medication_facts", e, fact_kind="plan_action", drug_text=action["drug"], drug_concept_id=concept("drug", action["drug"]),
             action=action["action"], status={"open": "open", "done": "done"}.get(action.get("status"), "open"), due_at=ts(action.get("due_at")))


def h_admission_note(e, p, fact, allergy_text):
    _common(e, p, fact, allergy_text)
    for item in p.get("allergies_to_verify") or []:   # F2 may not be signed until each one is verified
        if isinstance(item, dict) and item.get("substance"):
            fact("allergy_facts", e, substance_text=item["substance"], reaction=item.get("reaction") or None,
                 verification="verified" if item.get("verified") else "unverified",
                 substance_concept_id=concept("substance", item["substance"]) or concept("drug", item["substance"]))


def h_progress_note(e, p, fact, allergy_text):
    _common(e, p, fact, allergy_text)
    for order in p.get("orders") or []:                # investigations ordered in the note (F4)
        if isinstance(order, dict) and order.get("study"):
            fact("order_facts", e, order_kind="investigation", target_text=order["study"], priority=order.get("priority"),
                 status="requested", request_ref=order.get("request_id"))


def h_discharge_summary(e, p, fact, allergy_text):
    _common(e, p, fact, allergy_text)
    for med in p.get("medications") or []:             # the medicine list signed at discharge
        action, status = DISCHARGE_MED.get(str(med.get("status")).lower(), ("continue", "active"))
        fact("medication_facts", e, fact_kind="order", context="discharge", drug_text=med["drug"],
             drug_concept_id=concept("drug", med["drug"]), dose=med.get("dose"), route=med.get("route"),
             frequency=med.get("frequency"), action=action, status=status)


def h_nursing_note(e, p, fact, allergy_text):
    _common(e, p, fact, allergy_text)
    if p.get("temperature_c") is not None:
        fact("observation_facts", e, category="vital", label="Temperature", value_num=p["temperature_c"], unit="°C")


def h_referral(e, p, fact, allergy_text):
    fact("order_facts", e, order_kind="referral", target_text=p.get("specialty") or e["title"],
         priority={"emergency": "immediate"}.get(p.get("urgency"), p.get("urgency")), status="sent", request_ref=p.get("referral_id"))


def h_investigation_request(e, p, fact, allergy_text):
    fact("order_facts", e, order_kind="investigation", target_text=p["study"], priority=p.get("priority"),
         status={"approved": "requested", "requested": "requested", "sent": "sent"}.get(p.get("status"), "requested"),
         request_ref=p.get("request_id"))


def h_document_request(e, p, fact, allergy_text):
    for record in p.get("records") or []:
        fact("order_facts", e, order_kind="record_request", target_text=record,
             status="overdue" if p.get("status") == "overdue" else "requested", request_ref=p.get("request_id"))


def h_allergy_record(e, p, fact, allergy_text):
    fact("allergy_facts", e, substance_text=p["substance"], reaction=p.get("reaction"),
         criticality=p.get("criticality") if p.get("criticality") in ("low", "high", "unknown") else None,
         substance_concept_id=concept("substance", p["substance"]) or concept("drug", p["substance"]),
         verification="verified" if p.get("verified") else "unverified")


def h_registration(e, p, fact, allergy_text):
    for text in p.get("allergies") or []:
        allergy_text(e, text)
    if p.get("no_known_allergies"):
        fact("allergy_facts", e, assertion="negated")
    for problem in p.get("problems") or []:
        fact("condition_facts", e, condition_text=problem, role="problem_list")


def h_patient_lists_import(e, p, fact, allergy_text):
    h_registration(e, {"allergies": p.get("allergies"), "problems": p.get("problems")}, fact, allergy_text)


def h_med_order(e, p, fact, allergy_text):
    fact("medication_facts", e, fact_kind="order", drug_text=p["drug"], drug_concept_id=concept("drug", p["drug"]),
         dose=p.get("dose"), route=p.get("route"), frequency=p.get("frequency"), indication=p.get("indication"),
         context=p.get("kind") or "inpatient", status=ORDER_STATUS[p.get("status") or "active"],
         action=p.get("action") if p.get("action") in ("start", "continue", "change", "hold", "stop") else None)


def h_medication_administration(e, p, fact, allergy_text):
    fact("medication_facts", e, fact_kind="administration", drug_text=p["drug"], drug_concept_id=concept("drug", p["drug"]),
         dose=p.get("dose") or None, route=p.get("route") or None, status=p.get("status") or "given",
         effective_at=ts(p.get("given_at") or e["occurred_at"]))


def h_reconciliation_decision(e, p, fact, allergy_text):
    fact("medication_facts", e, fact_kind="decision", drug_text=p["drug"], drug_concept_id=concept("drug", p["drug"]),
         action=p["decision"], status="decided", indication=p.get("kind"))


def h_lab_result(e, p, fact, allergy_text):
    low, high = ref_range(p.get("reference_range"))
    value = p.get("value")
    fact("observation_facts", e, category="lab", label=p["name"], code_concept_id=concept("lab", p["name"]),
         value_num=number(value), value_text=None if number(value) is not None else str(value if value is not None else ""),
         unit=p.get("unit"), ref_low=low, ref_high=high, ref_text=p.get("reference_range"), flag=p.get("flag") or "unknown",
         review_status=p.get("review_status") or "unreviewed", effective_at=ts(p.get("collected_at") or e["occurred_at"]))


def h_vitals(e, p, fact, allergy_text):
    for key, (label, unit) in VITAL_KEYS.items():
        if p.get(key) is not None:
            fact("observation_facts", e, category="vital", label=label, value_num=p[key], unit=unit,
                 effective_at=ts(p.get("recorded_at") or e["occurred_at"]))


def h_device_reading(e, p, fact, allergy_text):
    value = p.get("value")
    fact("observation_facts", e, category={"vitals": "vital"}.get(p["category"], p["category"]), label=p["label"],
         value_num=number(value), value_text=None if number(value) is not None else str(value), unit=p.get("unit") or None,
         flag=p.get("flag") or "unknown", device=p.get("device"), effective_at=ts(p.get("recorded_at") or e["occurred_at"]))


def h_procedure(e, p, fact, allergy_text):
    fact("procedure_facts", e, procedure_text=p.get("procedure") or e["title"], billing_code=p.get("code"),
         performed_by=p.get("performed_by"))


def h_nursing_chart(e, p, fact, allergy_text):
    for entry in p.get("entries") or []:              # F3 round instructions for the nurses (said, not done)
        if isinstance(entry, dict) and str(entry.get("text", "")).strip():
            fact("instruction_facts", e, kind="nursing", text=entry["text"].strip())


def h_consent(e, p, fact, allergy_text):
    fact("consent_facts", e, consent_type=p.get("consent_type") or e.get("subtype") or "unspecified",
         assertion="affirmed" if p.get("granted", True) else "negated", captured_by=p.get("captured_by"), note=p.get("note") or None)


REGISTRY = {
    **{t: _common for t in NOTE_TYPES},
    "admission_note": h_admission_note, "progress_note": h_progress_note, "discharge_summary": h_discharge_summary,
    "nursing_note": h_nursing_note, "referral": h_referral, "investigation_request": h_investigation_request,
    "document_request": h_document_request, "allergy_record": h_allergy_record, "registration": h_registration,
    "patient_lists_import": h_patient_lists_import, "med_order": h_med_order,
    "medication_administration": h_medication_administration, "reconciliation_decision": h_reconciliation_decision,
    "lab_result": h_lab_result, "vitals": h_vitals, "device_reading": h_device_reading, "procedure": h_procedure,
    "nursing_chart": h_nursing_chart, "consent": h_consent,
    **{t: None for t in RECORD_ONLY},
}


def reference_data():
    def upsert(table, row):
        return insert(table, row).rstrip().removesuffix(";") + " ON CONFLICT DO NOTHING;"

    out = [upsert("concepts", {"id": c, "kind": k, "display": d, "norm_key": norm(d)}) for c, k, d in CONCEPTS]
    out += [upsert("concept_aliases", {"norm_key": n, "kind": k, "concept_id": c}) for n, k, c in ALIASES]
    out += [upsert("concept_relations", {"concept_id": a, "relation": r, "target_concept_id": b, "detail": d}) for a, r, b, d in RELATIONS]
    return out


def main(argv):
    stats = {}
    out = ["BEGIN;", *reference_data(), "COMMIT;"]
    if argv[0] == "--capture":
        captured = json.load(open(argv[1], encoding="utf-8"))
        for test, tables in captured.items():
            world = {t: [r for r in rows.values() if r] for t, rows in tables.items()}
            world["events"] = world.pop("timeline_events", [])
            tenant = "t_" + hashlib.sha1(test.encode()).hexdigest()[:10]
            out += [f"-- test {test}", "BEGIN;", *project_world(world, tenant, stats), "COMMIT;"]
        stats["tenants"] = len(captured)
    else:
        world = json.load(open(argv[0], encoding="utf-8"))
        out += ["BEGIN;", *project_world(world, TENANT, stats), "COMMIT;"]
    print("\n".join(out))
    print(json.dumps(stats, indent=1, sort_keys=True), file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
