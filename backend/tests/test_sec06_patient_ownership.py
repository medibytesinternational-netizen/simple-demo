"""SEC-06 part 1: a record belongs to its patient.

With patient B open (``X-Patient-Id``), a request that names patient A's record by id is a 404, the
same as a missing record, and writes nothing. Lists filtered by a visit accept only the open
patient's visits. A patient-id URL answers with THAT patient's visit, never the open patient's, and
consent is stored only on one of the patient's own visits. Same-patient requests work as before.

Patient A is the seeded demo patient; patient B is registered in each test (temporary database).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from app.db import SessionLocal
from app.main import app
from app.models import (
    Alert,
    Document,
    DocumentRequest,
    Draft,
    Encounter,
    InvestigationRequest,
    Patient,
    Referral,
    Task,
    TimelineEvent,
)

from .helpers import SHORT_VISIT, generate_note, snapshot as _snapshot

A_ID = "pat_ravi"


# ---------------------------------------------------------------- helpers
def _register_b(client) -> str:
    response = client.post("/api/patients", json={"name": "Test Patient B", "age": 40, "sex": "F", "no_known_allergies": True})
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        return next(p.id for p in db.scalars(select(Patient)) if p.id != A_ID)


@pytest.fixture()
def two(client):
    """Patient A's records (seeded, plus one generated discharge draft) and a registered patient B."""
    a = {"X-Patient-Id": A_ID}
    assert client.post("/api/discharge/generate", headers=a).status_code == 200
    b_id = _register_b(client)
    with SessionLocal() as db:
        def first(model, *where):
            row = db.scalars(select(model).where(model.patient_id == A_ID, *where)).first()
            assert row is not None, model.__name__
            return row.id

        tasks = list(db.scalars(select(Task).where(Task.patient_id == A_ID)))
        return SimpleNamespace(
            a=a,
            b={"X-Patient-Id": b_id},
            b_id=b_id,
            enc_a=db.scalars(select(Encounter).where(Encounter.patient_id == A_ID, Encounter.status == "active")).first().id,
            enc_b=db.scalars(select(Encounter).where(Encounter.patient_id == b_id)).first().id,
            draft=db.scalars(select(Draft).where(Draft.patient_id == A_ID).order_by(Draft.created_at.desc())).first().id,
            alerts=[r.id for r in db.scalars(select(Alert).where(Alert.patient_id == A_ID, Alert.status == "open"))],
            lab=first(TimelineEvent, TimelineEvent.type == "lab_result"),
            open_task=next(t.id for t in tasks if t.status not in ("completed", "cancelled")),
            done_task=next(t.id for t in tasks if t.status == "completed"),
            referral=first(Referral),
            investigation=first(InvestigationRequest),
            document_request=first(DocumentRequest),
            document=first(Document),
        )


# (name, method, path, body, same-patient status: None means "accepted or refused for a business
# reason, never 404"). Paths are filled from the fixture.
WRITES = [
    ("alert acknowledge", "post", "/api/alerts/{alerts[0]}/acknowledge", None, 200),
    ("alert dismiss", "post", "/api/alerts/{alerts[1]}/dismiss",
     {"category": "false_positive", "reason": "Reviewed in the test suite"}, 200),
    ("lab review", "post", "/api/labs/{lab}/review", None, 200),
    ("draft edit", "patch", "/api/drafts/{draft}", {"content": {"note": "edited"}}, 200),
    ("draft approve", "post", "/api/drafts/{draft}/approve", {}, None),
    ("draft reject", "post", "/api/drafts/{draft}/reject", {"reason": "Rejected in the test suite"}, 200),
    ("draft verify allergy", "post", "/api/drafts/{draft}/verify-allergy", {"substance": "Penicillin"}, None),
    ("task urgent", "post", "/api/tasks/{open_task}/urgent", None, 200),
    ("task assign", "post", "/api/tasks/{open_task}/assign", {"assigned_to": "Nurse Anita Rao"}, 200),
    ("task escalate", "post", "/api/tasks/{open_task}/escalate", {"reason": "Escalated in the test suite"}, 200),
    ("task acknowledge", "post", "/api/tasks/{open_task}/acknowledge", None, 200),
    ("task update", "patch", "/api/tasks/{open_task}", {"status": "acknowledged"}, 200),
    ("task reopen", "post", "/api/tasks/{done_task}/reopen", {"reason": "Reopened in the test suite"}, 200),
    ("referral acknowledge", "post", "/api/referrals/{referral}/acknowledge", {}, 200),
    ("referral complete", "post", "/api/referrals/{referral}/complete", {"response_summary": "Seen"}, 200),
    ("investigation export", "post", "/api/investigation-requests/{investigation}/export", None, 200),
    ("document request export", "post", "/api/document-requests/{document_request}/export", None, 200),
    ("document request match", "post", "/api/document-requests/{document_request}/match",
     {"document_id": "{document}"}, None),
]

READS = ["/api/drafts/{draft}", "/api/discharge/{draft}/print"]
ENCOUNTER_LISTS = ["/api/alerts", "/api/investigation-requests", "/api/referrals", "/api/tasks", "/api/document-requests"]


def _call(client, two, method, path, body, headers):
    kwargs = {"headers": headers}
    if body is not None:
        kwargs["json"] = {k: v.format(**vars(two)) if isinstance(v, str) else v for k, v in body.items()}
    return getattr(client, method)(path.format(**vars(two)), **kwargs)


# ---------------------------------------------------------------- writes
@pytest.mark.parametrize("name,method,path,body,_ok", WRITES, ids=[w[0] for w in WRITES])
def test_another_patients_record_cannot_be_changed(client, two, name, method, path, body, _ok):
    before = _snapshot()
    response = _call(client, two, method, path, body, two.b)
    assert response.status_code == 404, response.text
    assert _snapshot() == before, f"{name}: a refused request changed the database or the stored files"


@pytest.mark.parametrize("name,method,path,body,ok", WRITES, ids=[w[0] for w in WRITES])
def test_the_patients_own_record_still_works(client, two, name, method, path, body, ok):
    response = _call(client, two, method, path, body, two.a)
    if ok is None:
        assert response.status_code != 404 and response.status_code < 500, response.text
    else:
        assert response.status_code == ok, response.text


def test_a_refused_lab_review_leaves_its_abnormal_result_alert_open(client, two):
    with SessionLocal() as db:
        open_before = {a.id for a in db.scalars(select(Alert).where(Alert.patient_id == A_ID, Alert.status == "open"))}
    assert client.post(f"/api/labs/{two.lab}/review", headers=two.b).status_code == 404
    with SessionLocal() as db:
        open_after = {a.id for a in db.scalars(select(Alert).where(Alert.patient_id == A_ID, Alert.status == "open"))}
    assert open_after == open_before


def test_an_allergy_cannot_cite_another_patients_event_as_its_source(client, two):
    draft = generate_note(client, "F2", SHORT_VISIT)  # patient A's admission draft
    substance = draft["content"]["allergies_to_verify"][0]["substance"]
    assert client.post(f"/api/patients/{two.b_id}/consents", headers=two.b, json={"granted": True}).status_code == 200
    with SessionLocal() as db:
        b_event = db.scalars(select(TimelineEvent).where(TimelineEvent.patient_id == two.b_id)).first().id
    path = f"/api/drafts/{draft['id']}/verify-allergy"
    before = _snapshot()
    refused = client.post(path, headers=two.a, json={"substance": substance, "source_event_id": b_event})
    assert refused.status_code == 404, refused.text
    assert _snapshot() == before
    own = client.post(path, headers=two.a, json={"substance": substance, "source_event_id": two.lab})
    assert own.status_code == 200, own.text


# ---------------------------------------------------------------- reads
@pytest.mark.parametrize("path", READS)
def test_another_patients_draft_cannot_be_read(client, two, path):
    assert client.get(path.format(**vars(two)), headers=two.b).status_code == 404
    assert client.get(path.format(**vars(two)), headers=two.a).status_code == 200


@pytest.mark.parametrize("path", ENCOUNTER_LISTS)
def test_lists_accept_only_the_open_patients_visits(client, two, path):
    assert client.get(path, params={"encounter_id": two.enc_a}, headers=two.b).status_code == 404
    assert client.get(path, params={"encounter_id": two.enc_b}, headers=two.b).status_code == 200
    assert client.get(path, params={"encounter_id": two.enc_a}, headers=two.a).status_code == 200


def test_a_refused_task_list_runs_no_escalation(client, two):
    """Reading the task board escalates overdue tasks; a refused read must not get that far."""
    from datetime import timedelta

    from app.db import utcnow

    with SessionLocal() as db:  # make one of A's open tasks overdue, so an escalation would change it
        task = db.get(Task, two.open_task)
        task.due_at, task.escalation_level = utcnow() - timedelta(hours=48), 0
        db.commit()
    before = _snapshot()
    refused = client.get("/api/tasks", params={"encounter_id": two.enc_a}, headers=two.b)
    assert refused.status_code == 404, refused.text
    assert _snapshot() == before
    # Control: the same read as patient A is allowed and does escalate the task.
    assert client.get("/api/tasks", params={"encounter_id": two.enc_a}, headers=two.a).status_code == 200
    with SessionLocal() as db:
        assert db.get(Task, two.open_task).escalation_level > 0


def test_print_with_missing_or_invalid_patient_context_reveals_nothing(client, two):
    """The frontend now fetches the print view with the session headers; without them nothing leaks."""
    assert client.post("/api/discharge/generate", headers=two.b).status_code == 200
    with SessionLocal() as db:
        b_draft = db.scalars(select(Draft).where(Draft.patient_id == two.b_id)).first().id
    path = f"/api/discharge/{b_draft}/print"
    own = client.get(path, headers=two.b)
    assert own.status_code == 200 and "Test Patient B" in own.text
    refused = {
        "no header (the default patient is not B)": client.get(path),
        "empty header": client.get(path, headers={"X-Patient-Id": ""}),
        "another patient open": client.get(path, headers=two.a),
        "unknown patient": client.get(path, headers={"X-Patient-Id": "pat_does_not_exist"}),
    }
    for case, response in refused.items():
        assert response.status_code in (403, 404), (case, response.status_code)
        assert "Test Patient B" not in response.text, case


def test_document_requests_list_only_the_open_patients_requests(client, two):
    ids_a = {r["id"] for r in client.get("/api/document-requests", headers=two.a).json()["requests"]}
    assert two.document_request in ids_a
    assert client.get("/api/document-requests", headers=two.b).json()["requests"] == []


# ---------------------------------------------------------------- patient-id URLs
@pytest.mark.parametrize("path", [f"/api/patients/{A_ID}", f"/api/patients/{A_ID}/state", f"/api/patients/{A_ID}/progress"])
def test_a_patient_url_answers_with_that_patients_own_visit(client, two, path):
    """The patient list reads every patient by URL while another is open; it must never mix them."""
    with_a_open = client.get(path, headers=two.a)
    with_b_open = client.get(path, headers=two.b)
    assert with_a_open.status_code == with_b_open.status_code == 200
    assert with_b_open.json() == with_a_open.json()


def test_consent_is_stored_on_the_url_patients_own_visit(client, two):
    response = client.post(f"/api/patients/{A_ID}/consents", headers=two.b, json={"consent_type": "treatment"})
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        event = db.scalars(
            select(TimelineEvent).where(TimelineEvent.type == "consent", TimelineEvent.subtype == "treatment")
            .order_by(TimelineEvent.created_at.desc())
        ).first()
        encounter = db.get(Encounter, event.encounter_id)
    assert event.patient_id == A_ID and encounter.patient_id == A_ID


def test_consent_on_another_patients_visit_is_refused(client, two):
    path = f"/api/patients/{A_ID}/consents"
    before = _snapshot()
    refused = client.post(path, params={"encounter_id": two.enc_b}, headers=two.a, json={"consent_type": "treatment"})
    assert refused.status_code == 404, refused.text
    assert _snapshot() == before
    own = client.post(path, params={"encounter_id": two.enc_a}, headers=two.a, json={"consent_type": "treatment"})
    assert own.status_code == 200, own.text


# ---------------------------------------------------------------- coverage
# Every route with a record id in its path is either covered above or already enforces ownership
# (or is not patient-scoped). A new id route fails here until someone decides which.
COVERED = {
    ("POST", "/api/alerts/{alert_id}/acknowledge"), ("POST", "/api/alerts/{alert_id}/dismiss"),
    ("POST", "/api/labs/{event_id}/review"),
    ("GET", "/api/drafts/{draft_id}"), ("PATCH", "/api/drafts/{draft_id}"), ("POST", "/api/drafts/{draft_id}/approve"),
    ("POST", "/api/drafts/{draft_id}/reject"), ("POST", "/api/drafts/{draft_id}/verify-allergy"),
    ("GET", "/api/discharge/{draft_id}/print"),
    ("POST", "/api/tasks/{task_id}/urgent"), ("POST", "/api/tasks/{task_id}/assign"),
    ("POST", "/api/tasks/{task_id}/escalate"), ("POST", "/api/tasks/{task_id}/acknowledge"),
    ("PATCH", "/api/tasks/{task_id}"), ("POST", "/api/tasks/{task_id}/reopen"),
    ("POST", "/api/referrals/{referral_id}/acknowledge"), ("POST", "/api/referrals/{referral_id}/complete"),
    ("POST", "/api/investigation-requests/{request_id}/export"),
    ("POST", "/api/document-requests/{request_id}/export"), ("POST", "/api/document-requests/{request_id}/match"),
}
ALREADY_OWNED = {
    ("GET", "/api/documents/{document_id}"), ("GET", "/api/documents/{document_id}/image"),
    ("GET", "/api/documents/{document_id}/file"), ("POST", "/api/documents/{document_id}/confirm-field"),
    ("POST", "/api/documents/{document_id}/fields"), ("POST", "/api/documents/{document_id}/commit"),
    ("GET", "/api/events/{event_id}"), ("POST", "/api/drafts/{draft_id}/revise"),
    ("POST", "/api/drafts/{draft_id}/accept-tasks"), ("PATCH", "/api/referrals/form/{draft_id}"),
    ("POST", "/api/referrals/form/{draft_id}/approve"), ("POST", "/api/referrals/form/{draft_id}/discard"),
    ("POST", "/api/medications/orders/{event_id}/administrations"),
    ("POST", "/api/medications/reconciliation/{discrepancy_id}/resolve"),
    ("GET", "/api/notes/transcriptions/{audio_id}"), ("GET", "/api/notes/transcribe/{audio_id}"),
}
NOT_PATIENT_RECORDS = {("GET", "/api/intake/{intake_id}"), ("GET", "/api/audit/{entity_id}")}  # pre-registration; hospital-wide (SEC-05/11)


def test_every_record_id_route_is_classified():
    found = {
        (method, route.path)
        for route in app.routes if isinstance(route, APIRoute) and "{" in route.path and "{patient_id}" not in route.path
        for method in route.methods
    }
    assert found == COVERED | ALREADY_OWNED | NOT_PATIENT_RECORDS
