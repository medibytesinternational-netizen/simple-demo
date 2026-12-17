"""Phase 3: a record opens, changes or prints only for the patient who is open.

Patient A is the demo patient (Ravi, open by default); patient B is registered through the API and owns
one record of every kind. Acting on B's record while A is open must answer 404 exactly as an unknown id
does, and must change nothing. With B open the same call reaches the record.

What this does NOT show, on purpose: X-Patient-Id is chosen by the browser, and any signed-in user may
open any registered patient. These tests prove records are bound to the open patient and ids cannot be
probed; they do not establish care-team confidentiality (a separate decision).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect as sa_inspect, select

from app.config import settings
from app.db import SessionLocal
from app.models import (
    Alert, AuditEntry, Document, Draft, DocumentRequest, Encounter, InvestigationRequest, Referral, Task,
    TimelineEvent,
)

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, inject_event, owner_session, user
from .test_phase2_auth import CSRF, PASSWORD, browser, sign_in  # noqa: F401  (browser is a fixture)

A_ENCOUNTER = "enc_ipd_1"
UNKNOWN = "no_such_record_123"
SENIOR_NAME = "Dr. Arjun Rao"
WHEN = datetime(2026, 10, 20, 9, 0)


# ---------------------------------------------------------------- the two patients and B's records
@pytest.fixture()
def world(client):
    """Patient B (registered) with one record of every kind, and a few extra records for A."""
    registered = client.post(
        "/api/patients", json={"name": "Priya Nair", "age": 34, "sex": "Female", "allergies": ["Penicillin - rash"]},
        headers=user(ADMIN),
    )
    assert registered.status_code == 200, registered.text
    b_patient = registered.json()["patient"]["id"]
    b_encounter = registered.json()["encounter"]["id"]
    sections = {"sections": [{"heading": "Course", "paragraphs": [{"text": "Settled."}]}], "medications": []}

    def draft(draft_id, feature, status, patient=b_patient, encounter=b_encounter, content=None):
        """A draft as the clinical schema allows it: a signed one points at the event it committed, a rejected
        one carries its reason."""
        fields = {}
        if status == "approved":
            fields = {"approved_by": SENIOR_NAME, "committed_event_id": inject_event(
                patient_id=patient, encounter_id=encounter, type="progress_note", title=f"Signed {draft_id}",
                occurred_at=WHEN, source="human")}
        if status == "rejected":
            fields = {"rejected_reason": "Rejected for the test"}
        return Draft(id=draft_id, feature=feature, patient_id=patient, encounter_id=encounter, status=status,
                     content=content if content is not None else {}, evidence_event_ids=[], created_from_event_ids=[], **fields)

    rows = [
        # B's records
        draft("drf_b_f1", "F1", "draft_ready"),
        draft("drf_b_f2", "F2", "draft_ready", content={"allergies_to_verify": [{"substance": "Penicillin", "verified": False}]}),
        draft("drf_b_f3", "F3", "approved", content={"proposed_tasks": [{"title": "Repeat bloods", "detail": "x", "priority": "routine"}]}),
        draft("drf_b_f9_signed", "F9", "approved", content=sections),
        draft("drf_b_f9_open", "F9", "draft_ready", content=sections),
        Alert(id="alr_b", patient_id=b_patient, encounter_id=b_encounter, rule_id="R1", dedupe_key="R1:b:test",
              severity="warning", status="open", title="B alert", evidence_event_ids=[]),
        Referral(id="ref_b", patient_id=b_patient, encounter_id=b_encounter, specialty="Nephrology", status="sent"),
        Task(id="tsk_b", patient_id=b_patient, encounter_id=b_encounter, title="B task", status="accepted",
             priority="routine", owner=SENIOR_NAME, assigned_to=SENIOR_NAME, assignee_role="senior_doctor", due_at=WHEN),
        DocumentRequest(id="dreq_b", patient_id=b_patient, encounter_id=b_encounter, request_type="records",
                        records_requested=[], recipient="Dr. X", status="draft"),
        InvestigationRequest(id="inv_b", patient_id=b_patient, encounter_id=b_encounter, request_type="laboratory",
                             study="CBC", status="approved"),
        # A's own records, so lists can be checked in both directions
        draft("drf_a_f9_signed", "F9", "approved", "pat_ravi", A_ENCOUNTER, sections),
        draft("drf_a_f9_open", "F9", "draft_ready", "pat_ravi", A_ENCOUNTER, sections),
        draft("drf_a_f9_rejected", "F9", "rejected", "pat_ravi", A_ENCOUNTER, sections),
        draft("drf_a_f1_signed", "F1", "approved", "pat_ravi", A_ENCOUNTER, sections),
        Alert(id="alr_a", patient_id="pat_ravi", encounter_id=A_ENCOUNTER, rule_id="R1", dedupe_key="R1:a:test",
              severity="warning", status="open", title="A alert", evidence_event_ids=[]),
        Referral(id="ref_a", patient_id="pat_ravi", encounter_id=A_ENCOUNTER, specialty="Cardiology", status="sent"),
        Task(id="tsk_a", patient_id="pat_ravi", encounter_id=A_ENCOUNTER, title="A task", status="accepted",
             priority="routine", owner=SENIOR_NAME, assigned_to=SENIOR_NAME, assignee_role="senior_doctor", due_at=WHEN),
        DocumentRequest(id="dreq_a", patient_id="pat_ravi", encounter_id=A_ENCOUNTER, request_type="records",
                        records_requested=[], recipient="Dr. Y", status="draft"),
        InvestigationRequest(id="inv_a", patient_id="pat_ravi", encounter_id=A_ENCOUNTER, request_type="laboratory",
                             study="CBC", status="approved"),
    ]
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
    b_lab = inject_event(patient_id=b_patient, encounter_id=b_encounter, type="lab_result", title="Sodium — 126 mmol/L",
                         payload={"name": "Sodium", "value": "126", "unit": "mmol/L", "reference_range": "135-145",
                                  "flag": "low", "review_status": "unreviewed", "collected_at": WHEN.isoformat()},
                         source="test_feed", author_type="system", author_name="Test lab feed", occurred_at=WHEN)
    b_event = inject_event(patient_id=b_patient, encounter_id=b_encounter, type="progress_note", title="B only",
                           occurred_at=WHEN, source="human")
    return SimpleNamespace(
        patient=b_patient, encounter=b_encounter,
        ids={"draft_f1": "drf_b_f1", "draft_f2": "drf_b_f2", "draft_f3": "drf_b_f3", "alert": "alr_b", "referral": "ref_b",
             "task": "tsk_b", "dreq": "dreq_b", "inv": "inv_b", "lab": b_lab, "event": b_event,
             "f9_signed": "drf_b_f9_signed", "f9_open": "drf_b_f9_open"},
        as_b={"X-Patient-Id": b_patient},
    )


def _snapshot() -> dict:
    """Every row of every record type the routes below can change, plus the audit trail and the timeline."""
    out = {}
    with SessionLocal() as db:
        for model in (Draft, Alert, Referral, Task, DocumentRequest, InvestigationRequest, TimelineEvent, AuditEntry):
            columns = [c.key for c in sa_inspect(model).mapper.column_attrs]
            out[model.__name__] = sorted(str([getattr(row, c) for c in columns]) for row in db.scalars(select(model)))
    return out


# ---------------------------------------------------------------- every by-id route
@dataclass
class Case:
    name: str
    method: str
    path: str                 # "{id}" is replaced by the record's id
    record: str               # key into world.ids
    label: str                # the not-found message names this record: "<label> not found"
    body: dict | None = None
    ok: set = field(default_factory=lambda: {200})  # answers that show the record was reached (B open)


CASES = [
    Case("draft-read", "GET", "/api/drafts/{id}", "draft_f1", "Draft"),
    Case("draft-edit", "PATCH", "/api/drafts/{id}", "draft_f1", "Draft", {"content": {}}, {200, 400, 422}),
    Case("draft-verify-allergy", "POST", "/api/drafts/{id}/verify-allergy", "draft_f2", "Draft", {"substance": "Penicillin"}, {200, 400}),
    Case("draft-approve", "POST", "/api/drafts/{id}/approve", "draft_f1", "Draft", {}, {200, 400, 403, 409}),
    Case("draft-revise", "POST", "/api/drafts/{id}/revise", "draft_f1", "Draft", None, {200, 400, 403, 409}),
    Case("draft-reject", "POST", "/api/drafts/{id}/reject", "draft_f1", "Draft", {"reason": "Wrong patient chart opened"}, {200, 400, 403}),
    Case("draft-accept-tasks", "POST", "/api/drafts/{id}/accept-tasks", "draft_f3", "Draft", {"indices": [0]}, {200, 400}),
    Case("alert-acknowledge", "POST", "/api/alerts/{id}/acknowledge", "alert", "Alert"),
    Case("alert-dismiss", "POST", "/api/alerts/{id}/dismiss", "alert", "Alert",
         {"category": "false_positive", "reason": "Not relevant to this patient"}),
    Case("referral-acknowledge", "POST", "/api/referrals/{id}/acknowledge", "referral", "Referral", {}),
    Case("referral-complete", "POST", "/api/referrals/{id}/complete", "referral", "Referral", {"response_summary": "Seen and advised"}),
    Case("task-urgent", "POST", "/api/tasks/{id}/urgent", "task", "Task"),
    Case("task-assign", "POST", "/api/tasks/{id}/assign", "task", "Task", {"assigned_to": SENIOR_NAME}),
    Case("task-acknowledge", "POST", "/api/tasks/{id}/acknowledge", "task", "Task", {}, {200, 400, 409}),
    Case("task-escalate", "POST", "/api/tasks/{id}/escalate", "task", "Task", {"reason": "No progress for two hours"}, {200, 400, 409}),
    Case("task-reopen", "POST", "/api/tasks/{id}/reopen", "task", "Task", {"reason": "Needs another look"}, {200, 400, 409}),
    Case("task-update", "PATCH", "/api/tasks/{id}", "task", "Task", {"status": "in_progress"}, {200, 400, 409}),
    Case("discharge-print", "GET", "/api/discharge/{id}/print", "f9_signed", "Draft"),
    Case("investigation-export", "POST", "/api/investigation-requests/{id}/export", "inv", "Investigation request", None, {200, 409}),
    Case("document-request-export", "POST", "/api/document-requests/{id}/export", "dreq", "Request"),
    Case("lab-review", "POST", "/api/labs/{id}/review", "lab", "Event"),
    Case("event-read", "GET", "/api/events/{id}", "event", "Event"),
]


def _call(client, case: Case, record_id: str, **kwargs):
    return client.request(case.method, case.path.format(id=record_id), json=case.body, **kwargs)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_another_patients_record_is_not_found_and_nothing_changes(client, world, case):
    """A is open. B's record answers 404, word for word like an unknown id, and no row, audit or event changes."""
    before = _snapshot()
    foreign = _call(client, case, world.ids[case.record])
    unknown = _call(client, case, UNKNOWN)
    assert foreign.status_code == 404, foreign.text
    assert foreign.json() == unknown.json() and unknown.status_code == 404
    assert foreign.json()["detail"] == f"{case.label} not found"
    assert _snapshot() == before


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_the_same_call_reaches_the_record_when_its_patient_is_open(client, world, case):
    """B is open (X-Patient-Id): the record is found. Workflow rules may still say 400/409, never 'not found'."""
    response = _call(client, case, world.ids[case.record], headers=world.as_b)
    assert response.status_code in case.ok, response.text
    if response.status_code == 404:
        assert response.json()["detail"] != f"{case.label} not found"


# ---------------------------------------------------------------- lists named by consultation
LISTS = ["/api/alerts", "/api/tasks", "/api/referrals", "/api/investigation-requests", "/api/document-requests",
         "/api/discharge/readiness", "/api/medications/reconciliation", "/api/revenue/claim-prep"]


@pytest.mark.parametrize("path", LISTS)
def test_naming_another_patients_consultation_is_404_like_an_unknown_one(client, world, path):
    who = user(ADMIN) if path == "/api/revenue/claim-prep" else {}  # billing is the Admin's (revenue_work)
    foreign = client.get(f"{path}?encounter_id={world.encounter}", headers=who)
    unknown = client.get(f"{path}?encounter_id=enc_no_such", headers=who)
    assert foreign.status_code == 404
    assert (foreign.status_code, foreign.json()) == (unknown.status_code, unknown.json())
    assert client.get(f"{path}?encounter_id={A_ENCOUNTER}", headers=who).status_code == 200  # the open patient's own is fine
    assert client.get(f"{path}?encounter_id={world.encounter}", headers={**who, **world.as_b}).status_code == 200


def test_lists_show_only_the_open_patients_records(client, world):
    def ids(path, key, headers=None):
        response = client.get(path, headers=headers)
        assert response.status_code == 200, (path, response.text)
        return {row["id"] for row in response.json()[key]}

    lists = [("/api/alerts", "alerts", "alr_a", "alr_b"), ("/api/tasks", "tasks", "tsk_a", "tsk_b"),
             ("/api/referrals", "referrals", "ref_a", "ref_b"),
             ("/api/investigation-requests", "requests", "inv_a", "inv_b"),
             ("/api/document-requests", "requests", "dreq_a", "dreq_b")]
    for path, key, mine, theirs in lists:
        a_open, b_open = ids(path, key), ids(path, key, world.as_b)
        assert mine in a_open and theirs not in a_open, f"{path} with A open"
        assert theirs in b_open and mine not in b_open, f"{path} with B open"


# ---------------------------------------------------------------- discharge printing
def test_print_needs_an_f9_discharge_summary_that_is_signed(client, world):
    printed = client.get("/api/discharge/drf_a_f9_signed/print")
    assert printed.status_code == 200 and "Discharge summary" in printed.text and "Settled." in printed.text
    unsigned = client.get("/api/discharge/drf_a_f9_open/print")
    assert unsigned.status_code == 409 and "Sign the discharge summary" in unsigned.json()["detail"]
    assert client.get("/api/discharge/drf_a_f9_rejected/print").status_code == 409
    not_a_summary = client.get("/api/discharge/drf_a_f1_signed/print")  # a signed OPD note is not a discharge summary
    assert not_a_summary.status_code == 404 and not_a_summary.json() == client.get(f"/api/discharge/{UNKNOWN}/print").json()


def test_print_of_another_patients_summary_is_refused_in_every_state(client, world):
    for key in ("f9_signed", "f9_open"):
        foreign = client.get(f"/api/discharge/{world.ids[key]}/print")
        assert foreign.status_code == 404 and foreign.json()["detail"] == "Draft not found"
    assert client.get("/api/discharge/drf_b_f9_signed/print", headers=world.as_b).status_code == 200
    assert client.get("/api/discharge/drf_b_f9_open/print", headers=world.as_b).status_code == 409
    assert client.get("/api/discharge/drf_a_f9_signed/print", headers=world.as_b).status_code == 404


# ---------------------------------------------------------------- consent: the consultation must be the patient's
def test_a_consent_is_never_recorded_on_another_patients_consultation(client, world):
    body = {"consent_type": "consultation_capture", "granted": True, "note": "t"}
    before = _snapshot()
    on_theirs = client.post(f"/api/patients/pat_ravi/consents?encounter_id={world.encounter}", json=body)
    on_unknown = client.post(f"/api/patients/pat_ravi/consents?encounter_id=enc_no_such", json=body)
    on_ravis_for_b = client.post(f"/api/patients/{world.patient}/consents?encounter_id={A_ENCOUNTER}", json=body)
    for response in (on_theirs, on_unknown, on_ravis_for_b):
        assert response.status_code == 404, response.text
    assert on_theirs.json() == on_unknown.json() == on_ravis_for_b.json()
    assert _snapshot() == before
    # Their own consultation, and the default one, still work.
    assert client.post(f"/api/patients/pat_ravi/consents?encounter_id={A_ENCOUNTER}", json=body).status_code == 200
    assert client.post(f"/api/patients/{world.patient}/consents?encounter_id={world.encounter}", json=body).status_code == 200
    assert client.post("/api/patients/pat_ravi/consents", json=body).status_code == 200


# ---------------------------------------------------------------- other patients' ids on the whole surface
def test_an_unknown_consultation_answers_404_not_400_everywhere_the_open_patient_is_checked(client, world):
    for path in ("/api/discharge/readiness", "/api/medications", "/api/notes/latest", "/api/icu/flow-sheet"):
        response = client.get(f"{path}?encounter_id=enc_no_such")
        assert response.status_code == 404, (path, response.status_code)


# ---------------------------------------------------------------- matching a document to a request
def _add_document(doc_id: str, patient_id: str, doc_type: str = "records") -> None:
    with SessionLocal() as db:
        db.add(Document(id=doc_id, patient_id=patient_id, filename=f"{doc_id}.pdf", mime="application/pdf", path="",
                        image_kind="file", doc_type=doc_type, ocr_status="reviewed", extracted={"fields": []}))
        db.commit()


def test_matching_another_patients_document_answers_exactly_like_an_unknown_document(client, world):
    _add_document("doc_of_b", world.patient)
    _add_document("doc_of_a", "pat_ravi")
    path = "/api/document-requests/dreq_a/match"
    before = _snapshot()
    foreign = client.post(path, json={"document_id": "doc_of_b"})
    unknown = client.post(path, json={"document_id": "doc_does_not_exist"})
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"detail": "Request or document not found"}
    assert foreign.text == unknown.text
    assert _snapshot() == before  # nothing matched, nothing audited
    # A request of the other patient, and one that does not exist, are the same answer too.
    for request_id, document_id in (("dreq_b", "doc_of_a"), ("dreq_b", "doc_of_b"), ("dreq_nope", "doc_of_a")):
        refused = client.post(f"/api/document-requests/{request_id}/match", json={"document_id": document_id})
        assert (refused.status_code, refused.json()) == (404, unknown.json()), (request_id, document_id)
    assert _snapshot() == before
    # The patient's own document still answers the patient's own request.
    matched = client.post(path, json={"document_id": "doc_of_a"})
    assert matched.status_code == 200 and matched.json()["status"] == "matched"
    # ...and with B open, B's document answers B's request.
    assert client.post("/api/document-requests/dreq_b/match", json={"document_id": "doc_of_b"},
                       headers=world.as_b).status_code == 200


def test_match_keeps_its_role_check_and_the_document_type_rule(client, world, browser):
    _add_document("doc_of_b", world.patient)
    nurse = _as(browser, NURSE)
    for body in ({"document_id": "doc_of_b"}, {"document_id": "doc_does_not_exist"}):
        denied = nurse.request("POST", "/api/document-requests/dreq_a/match", json=body, headers=CSRF)
        assert denied.status_code == 403, denied.text  # the role check is still first
    senior = _as(browser, SENIOR)
    foreign = senior.request("POST", "/api/document-requests/dreq_a/match", json={"document_id": "doc_of_b"}, headers=CSRF)
    unknown = senior.request("POST", "/api/document-requests/dreq_a/match", json={"document_id": "doc_none"}, headers=CSRF)
    assert (foreign.status_code, foreign.json()) == (unknown.status_code, unknown.json()) == (404, unknown.json())
    # An own-patient document of the wrong kind is still refused for a pre-authorisation request (not a 404).
    _add_document("doc_a_lab", "pat_ravi", doc_type="lab_report")
    with SessionLocal() as db:
        db.get(DocumentRequest, "dreq_a").request_type = "pre_auth"
        db.commit()
    wrong_kind = senior.request("POST", "/api/document-requests/dreq_a/match", json={"document_id": "doc_a_lab"}, headers=CSRF)
    assert wrong_kind.status_code == 400 and "pre-authorisation" in wrong_kind.json()["detail"]


# ---------------------------------------------------------------- the four roles, signed in for real
def _as(browser, user_id: str):
    page = browser()
    assert sign_in(page, user_id).status_code == 200
    return page


# (role, method, path, status while another patient is open, status once the record's own patient (B) is open)
ROLE_ROUTES = [
    (ADMIN, "GET", "/api/drafts/drf_b_f1", 404, 200),
    (SENIOR, "GET", "/api/drafts/drf_b_f1", 404, 200),
    (JUNIOR, "GET", "/api/drafts/drf_b_f1", 404, 200),
    (NURSE, "GET", "/api/drafts/drf_b_f1", 404, 200),
    (NURSE, "GET", "/api/discharge/drf_b_f9_signed/print", 404, 200),
    (NURSE, "POST", "/api/alerts/alr_b/acknowledge", 404, 200),   # clinical staff may acknowledge
    (SENIOR, "POST", "/api/alerts/alr_b/acknowledge", 404, 200),
    (ADMIN, "POST", "/api/alerts/alr_b/acknowledge", 403, 403),   # the Admin may not: role check still first
    (NURSE, "POST", "/api/alerts/alr_b/dismiss", 403, 403),       # only the Senior dismisses
    (JUNIOR, "POST", "/api/alerts/alr_b/dismiss", 403, 403),
    (SENIOR, "POST", "/api/alerts/alr_b/dismiss", 404, 200),
    (JUNIOR, "POST", "/api/tasks/tsk_b/urgent", 403, 403),        # only the task manager (Senior)
    (SENIOR, "POST", "/api/tasks/tsk_b/urgent", 404, 200),
    (NURSE, "POST", "/api/referrals/ref_b/acknowledge", 403, 403),  # only the Senior refers
    (SENIOR, "POST", "/api/referrals/ref_b/acknowledge", 404, 200),
]


@pytest.mark.parametrize("who, method, path, foreign, own", ROLE_ROUTES,
                         ids=[f"{r[0]}-{r[1]}-{r[2].split('/api/')[1]}" for r in ROLE_ROUTES])
def test_roles_keep_their_permissions_and_get_404_on_other_patients_records(browser, world, who, method, path, foreign, own):
    bodies = {"/dismiss": {"category": "false_positive", "reason": "Not relevant to this patient"}}
    body = next((v for k, v in bodies.items() if path.endswith(k)), {} if method == "POST" else None)
    page = _as(browser, who)
    response = page.request(method, path, json=body, headers=CSRF)
    assert response.status_code == foreign, (response.status_code, response.text)
    # With the record's own patient open, only the role check decides (403 for a role without the permission).
    response = page.request(method, path, json=body, headers={**CSRF, **world.as_b})
    assert response.status_code == own, (response.status_code, response.text)


def test_a_signed_in_user_cannot_use_a_header_or_body_to_reach_another_patients_record(browser, world):
    page = _as(browser, SENIOR)
    attempt = page.post("/api/drafts/drf_b_f1/reject", json={"reason": "Wrong patient chart opened", "actor": "Dr. Meera Shah"},
                        headers={**CSRF, "X-User-Id": ADMIN})
    assert attempt.status_code == 404
    with SessionLocal() as db:
        assert db.get(Draft, "drf_b_f1").status == "draft_ready"


# ---------------------------------------------------------------- tenant (PostgreSQL only)
pg_only = pytest.mark.skipif(not settings.database_url.startswith("postgresql"), reason="tenant_id is a PostgreSQL column")
OTHER_TENANT = "other_hospital"


@pg_only
def test_a_record_of_another_hospital_is_never_found_by_id(client, world):
    """Rows of another hospital, even under ids we know, answer exactly like an id that does not exist. (The
    tests may connect as a superuser, which bypasses row-level security, so this proves the application's own
    tenant-keyed lookup; the database policy is proved with the real application login in test_phase4_rls.py.)"""
    from sqlalchemy import text

    if settings.clinical_pg_schema:  # the tenants table (and the foreign keys to it) exist only in this mode
        with owner_session() as db:  # the application login cannot write another hospital's rows
            db.execute(text("INSERT INTO tenants (id, name, timezone, environment) VALUES (:t, 'Other', 'Asia/Kolkata', 'demo') "
                            "ON CONFLICT (id) DO NOTHING"), {"t": OTHER_TENANT})
            db.commit()
    from app.models import Patient

    created = []
    try:
        with owner_session() as db:
            patient = Patient(id="pat_other_hospital", mrn="MB-9001", name="Other Hospital Patient", age=50, sex="Male",
                              allergies=[], problems=[], tenant_id=OTHER_TENANT)
            encounter = Encounter(id="enc_other_hospital", patient_id=patient.id, kind="OPD", status="active",
                                  admitted_at=WHEN, tenant_id=OTHER_TENANT)
            db.add_all([patient, encounter])
            db.flush()
            db.add_all([
                Draft(id="drf_other_hospital", feature="F9", patient_id=patient.id, encounter_id=encounter.id, status="draft_ready",
                      content={"sections": [], "medications": []}, evidence_event_ids=[], created_from_event_ids=[], tenant_id=OTHER_TENANT),
                Alert(id="alr_other_hospital", patient_id=patient.id, encounter_id=encounter.id, rule_id="R1", dedupe_key="R1:other:test", status="open",
                      title="x", evidence_event_ids=[], tenant_id=OTHER_TENANT),
                Task(id="tsk_other_hospital", patient_id=patient.id, encounter_id=encounter.id, title="x", status="accepted",
                     tenant_id=OTHER_TENANT),
            ])
            db.commit()
            created = ["x"]
        before = _snapshot()
        for method, path in (("GET", "/api/drafts/drf_other_hospital"), ("POST", "/api/alerts/alr_other_hospital/acknowledge"),
                             ("POST", "/api/tasks/tsk_other_hospital/urgent"), ("GET", "/api/discharge/drf_other_hospital/print")):
            real = client.request(method, path, json={} if method == "POST" else None)
            unknown = client.request(method, path.replace("other_hospital", "no_such_record"), json={} if method == "POST" else None)
            assert real.status_code == 404 and (real.status_code, real.json()) == (unknown.status_code, unknown.json()), path
        # Opening the other hospital's patient is refused too (the patient lookup is keyed on the hospital).
        assert client.get("/api/drafts", headers={"X-Patient-Id": "pat_other_hospital"}).status_code == 403
        assert _snapshot() == before
    finally:
        if created:
            with owner_session() as db:
                for table in ("tasks", "alerts", "drafts", "encounters", "patients"):
                    db.execute(text(f"DELETE FROM {table} WHERE tenant_id = :t"), {"t": OTHER_TENANT})
                if settings.clinical_pg_schema:
                    db.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": OTHER_TENANT})
                db.commit()
