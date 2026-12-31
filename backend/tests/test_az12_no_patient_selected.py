"""Authorization AZ-12 (D-AZ-11, clinical lead approved): no silent fallback to the demo patient.

In clinical mode (PostgreSQL with the clinical schema) a request without X-Patient-Id has no patient: /api/meta
names none, a route that needs the open patient answers 400, and the rest works. SQLite and the demo keep the
default patient. On SQLite the clinical-mode tests switch clinical_mode() on; on PostgreSQL clinical they run as is.
"""

from __future__ import annotations

import pytest

from app.errors import UserFacingError
from app.services import identity

from .helpers import ADMIN, SENIOR, user

RAVI = identity.DEFAULT_PATIENT_ID


@pytest.fixture()
def no_patient(client, monkeypatch):
    """Clinical mode, and a browser that has no patient open."""
    monkeypatch.setattr(identity, "clinical_mode", lambda: True)
    saved = client.headers.pop("X-Patient-Id", None)
    yield client
    if saved:
        client.headers["X-Patient-Id"] = saved


def test_meta_names_no_patient_and_no_encounter(no_patient):
    meta = no_patient.get("/api/meta")
    assert meta.status_code == 200, meta.text
    body = meta.json()
    assert body["patient"] is None and body["encounter"] is None
    assert body["user"]["id"] == SENIOR and body["allowed_actions"]  # the rest of /meta is unchanged


@pytest.mark.parametrize("path", ["/api/drafts", "/api/tasks", "/api/alerts", "/api/documents", "/api/dashboard"])
def test_a_route_that_needs_the_open_patient_answers_400(no_patient, path):
    answer = no_patient.get(path)
    assert answer.status_code == 400, answer.text
    assert answer.json()["detail"] == identity.NO_PATIENT


def test_a_write_that_needs_the_open_patient_answers_400_and_writes_nothing(no_patient):
    before = no_patient.get("/api/tasks", headers={"X-Patient-Id": RAVI}).json()["tasks"]
    answer = no_patient.post("/api/tasks", json={"title": "Check the drain"})
    assert answer.status_code == 400 and answer.json()["detail"] == identity.NO_PATIENT
    assert no_patient.get("/api/tasks", headers={"X-Patient-Id": RAVI}).json()["tasks"] == before  # not Ravi's


@pytest.mark.parametrize("path, actor", [
    ("/api/modules", SENIOR),
    ("/api/patients", SENIOR),
    ("/api/recent-patients", SENIOR),
    ("/api/hospital/patients", SENIOR),
    ("/api/hospital/dashboard", SENIOR),
    ("/api/my-work", SENIOR),
    ("/api/credits", SENIOR),
    (f"/api/patients/{RAVI}/state", SENIOR),  # the URL names the patient
    ("/api/care-team/review", ADMIN),
])
def test_routes_that_need_no_open_patient_still_work(no_patient, path, actor):
    answer = no_patient.get(path, headers=user(actor))
    assert answer.status_code == 200, answer.text


def test_a_selected_patient_works_as_before(no_patient):
    headers = {"X-Patient-Id": RAVI}
    meta = no_patient.get("/api/meta", headers=headers).json()
    ravi = no_patient.get(f"/api/patients/{RAVI}/state").json()
    assert meta["patient"]["id"] == RAVI and meta["encounter"]["id"] == ravi["encounter"]["id"]
    assert no_patient.get("/api/drafts", headers=headers).status_code == 200


def test_the_context_has_no_default_patient_in_clinical_mode(monkeypatch):
    monkeypatch.setattr(identity, "clinical_mode", lambda: True)
    tokens = identity.set_context(SENIOR, None)
    try:
        assert identity.selected_patient_id() is None
        with pytest.raises(UserFacingError, match="No patient is selected"):
            identity.current_patient_id()
    finally:
        identity.reset_context(tokens)


@pytest.mark.skipif(identity.clinical_mode(), reason="SQLite and the demo only: clinical mode has no default patient")
def test_sqlite_and_the_demo_keep_the_default_patient(client):
    assert "X-Patient-Id" not in client.headers
    meta = client.get("/api/meta").json()
    ravi = client.get(f"/api/patients/{RAVI}/state").json()
    assert meta["patient"]["id"] == RAVI and meta["encounter"]["id"] == ravi["encounter"]["id"]
    assert client.get("/api/drafts").status_code == 200
    tokens = identity.set_context(SENIOR, None)
    try:
        assert identity.current_patient_id() == RAVI
    finally:
        identity.reset_context(tokens)
