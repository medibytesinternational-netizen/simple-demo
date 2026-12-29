"""Authorization roadmap Phase 1: the central policy module (services/policy.py) and the access_denied event.

The module must answer exactly as the permission table did, and every refusal must be written once, without the
message, a name, a patient id or the request path.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi import HTTPException

from app.services import identity, policy, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .helpers import SYSTEM as SYSTEM_LINK
from .helpers import user

STAFF = (ADMIN, SENIOR, JUNIOR, NURSE)


@pytest.fixture()
def denied(client):
    """The access_denied events written during the test."""
    security_events.reset()
    grabbed = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [e for e in map(json.loads, grabbed) if e["event"] == security_events.ACCESS_DENIED]
    security_events.log.removeHandler(handler)
    security_events.reset()


# ------------------------------------------------------------------ decisions


@pytest.mark.parametrize("action", sorted(identity.PERMISSIONS))
def test_decide_answers_exactly_as_the_permission_table(action):
    for user_id in STAFF:
        person = identity.DIRECTORY[user_id]
        decision = policy.decide(action, person)
        assert decision.allowed is (person.role in identity.PERMISSIONS[action])
        assert identity.can(action, person) is decision.allowed
        assert decision.rule == policy.ROLE and decision.action == action


def test_an_unknown_action_is_refused_by_failing_loudly():
    with pytest.raises(KeyError):
        policy.decide("no_such_action", identity.DIRECTORY[ADMIN])
    with pytest.raises(KeyError):
        identity.require("no_such_action")


def test_no_actor_means_no_decision():
    tokens = identity.set_context(None, None)
    try:
        with pytest.raises(HTTPException) as refused:
            policy.decide("view_audit")
        assert refused.value.status_code == 401
    finally:
        identity.reset_context(tokens)


def test_patient_decision_is_only_whether_the_patient_is_registered(client):
    assert policy.decide_patient(None).allowed
    assert policy.decide_patient("pat_ravi").allowed
    refused = policy.decide_patient("pat_nobody")
    assert not refused.allowed and refused.rule == policy.PATIENT_UNAVAILABLE


# ------------------------------------------------------------------ refusals are written, answers unchanged


def _no_secrets(entry: dict) -> None:
    text = json.dumps(entry)
    assert "pat_" not in text  # no patient id
    for person in identity.DIRECTORY.values():
        assert person.name not in text  # no display name
    assert set(entry) <= {"ts", "event", "status", "tenant", "account", "role", "action", "rule", "method", "route",
                          "request_id", "repeats_not_logged"}


def test_a_role_refusal_answers_as_before_and_is_written_once(client, denied):
    response = client.get("/api/audit", headers=user(NURSE))
    assert response.status_code == 403
    assert response.json()["detail"] == "Nurse Anita Rao (nurse) may not view audit"
    [entry] = denied()
    assert entry | {"ts": None, "request_id": None, "tenant": None} == {
        "ts": None, "event": "access_denied", "status": 403, "tenant": None, "account": NURSE, "role": "nurse",
        "action": "view_audit", "rule": "role", "method": "GET", "route": "/api/audit", "request_id": None}
    assert entry["request_id"]
    _no_secrets(entry)


def test_an_allowed_request_writes_nothing(client, denied):
    assert client.get("/api/audit", headers=user(ADMIN)).status_code == 200
    assert client.get("/api/meta", headers=user(NURSE)).status_code == 200  # can() is a question, never a refusal
    assert denied() == []


def test_the_route_is_written_as_its_template_never_with_the_patient_id(client, denied):
    response = client.get("/api/patients/pat_nobody/state", headers=user(SENIOR))
    assert response.status_code == 403
    [entry] = denied()
    assert entry["rule"] == "patient_unavailable" and entry["route"] == "/api/patients/{patient_id}/state"
    _no_secrets(entry)


def test_another_patients_record_still_answers_404_and_is_written(client, denied):
    alerts = client.get("/api/alerts").json()["alerts"]
    record_of_ravi = alerts[0]["id"]
    other = {**user(SENIOR), "X-Patient-Id": _another_patient(client)}
    response = client.post(f"/api/alerts/{record_of_ravi}/acknowledge", headers=other)
    assert response.status_code == 404 and response.json()["detail"] == "Alert not found"
    [entry] = denied()
    assert entry["rule"] == "other_patient_record" and entry["status"] == 404
    assert entry["route"] == "/api/alerts/{alert_id}/acknowledge"
    _no_secrets(entry)
    # An id that does not exist answers the same and is not an authorization refusal.
    assert client.post("/api/alerts/alr_missing/acknowledge", headers=other).status_code == 404
    assert len(denied()) == 1


def test_a_document_of_another_patient_is_written_the_same_way(client, denied):
    documents = client.get("/api/documents").json()["documents"]
    assert documents, "the rehearsal data has documents for the demo patient"
    other = {**user(SENIOR), "X-Patient-Id": _another_patient(client)}
    response = client.get(f"/api/documents/{documents[0]['id']}", headers=other)
    assert response.status_code == 404 and response.json()["detail"] == "Document not found"
    [entry] = denied()
    assert (entry["rule"], entry["route"]) == ("other_patient_record", "/api/documents/{document_id}")
    _no_secrets(entry)


def test_a_check_inside_a_handler_is_written_too(client, denied):
    critical = next(a for a in client.get("/api/alerts").json()["alerts"] if a["severity"] == "critical")
    response = client.post(f"/api/alerts/{critical['id']}/acknowledge", headers=user(NURSE))
    assert response.status_code == 403 and "senior doctor must" in response.json()["detail"]
    [entry] = denied()
    assert (entry["rule"], entry["action"], entry["account"]) == ("role", "acknowledge_critical_alert", NURSE)


def test_a_system_only_action_without_the_link_is_written(client, denied):
    assert client.post("/api/alerts/evaluate", headers=user(ADMIN)).status_code == 403
    assert client.post("/api/alerts/evaluate", headers=SYSTEM_LINK).status_code == 200
    [entry] = denied()
    assert (entry["rule"], entry["action"], entry["account"]) == ("system_link", "run_rules", ADMIN)


def test_the_care_team_review_is_still_the_admins_only(client, denied):
    assert client.get("/api/care-team/review", headers=user(ADMIN)).status_code == 200
    for staff in (SENIOR, JUNIOR, NURSE):
        assert client.get("/api/care-team/review", headers=user(staff)).status_code == 403
    assert [e["action"] for e in denied()] == ["review_care_team"] * 3


def test_repeats_are_written_once_a_minute(client, denied, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(security_events, "_now", lambda: clock[0])
    for _ in range(5):
        assert client.get("/api/audit", headers=user(NURSE)).status_code == 403
    assert len(denied()) == 1
    clock[0] += security_events.REPEAT_WINDOW_SECONDS + 1
    assert client.get("/api/audit", headers=user(NURSE)).status_code == 403
    assert denied()[-1]["repeats_not_logged"] == 4
    assert client.get("/api/audit", headers=user(JUNIOR)).status_code == 403  # another account: its own event
    assert len(denied()) == 3


def test_a_failing_log_never_changes_the_answer(client, denied, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("log collector down")

    monkeypatch.setattr(security_events.log, "info", broken)
    response = client.get("/api/audit", headers=user(NURSE))
    assert response.status_code == 403 and response.json()["detail"] == "Nurse Anita Rao (nurse) may not view audit"


def _another_patient(client) -> str:
    created = client.post("/api/patients", headers=user(ADMIN), json={
        "name": "Policy Test Patient", "age": 40, "sex": "Female", "allergies": ["Penicillin - rash"]})
    assert created.status_code in (200, 201), created.text
    return created.json()["patient"]["id"]
