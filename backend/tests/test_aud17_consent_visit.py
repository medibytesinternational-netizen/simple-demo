"""AUD-17: a consent posted without a visit id goes on the visit of the patient in the URL, not the open patient's visit."""

from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Encounter, TimelineEvent

from .test_phase3_patient_access import A_ENCOUNTER, world  # noqa: F401  (the fixture: patient B with a visit)

BODY = {"consent_type": "consultation_capture", "granted": True, "note": "aud17"}


def _consents():
    db = SessionLocal()
    try:
        rows = list(db.scalars(select(TimelineEvent).where(TimelineEvent.type == "consent", TimelineEvent.body_text.contains("aud17"))))
        visits = {e.id: db.get(Encounter, e.encounter_id) for e in rows}
        return [(e.patient_id, e.encounter_id, visits[e.id].patient_id if visits[e.id] else None) for e in rows]
    finally:
        db.close()


def test_a_consent_for_b_with_a_open_lands_on_bs_visit(client, world):  # noqa: F811
    response = client.post(f"/api/patients/{world.patient}/consents", json=BODY)  # A is the open patient
    assert response.status_code == 200, response.text
    assert _consents() == [(world.patient, world.encounter, world.patient)]


def test_a_consent_for_a_with_b_open_lands_on_as_visit(client, world):  # noqa: F811
    response = client.post("/api/patients/pat_ravi/consents", json=BODY, headers=world.as_b)  # B is the open patient
    assert response.status_code == 200, response.text
    assert _consents() == [("pat_ravi", A_ENCOUNTER, "pat_ravi")]


def test_the_open_patients_own_default_still_works(client, world):  # noqa: F811
    assert client.post("/api/patients/pat_ravi/consents", json=BODY).status_code == 200
    assert client.post(f"/api/patients/{world.patient}/consents", json=BODY, headers=world.as_b).status_code == 200
    assert sorted(_consents()) == sorted([("pat_ravi", A_ENCOUNTER, "pat_ravi"), (world.patient, world.encounter, world.patient)])


def test_a_patient_without_a_visit_is_refused_not_given_another_ones(client, world):  # noqa: F811
    db = SessionLocal()
    try:
        for visit in db.scalars(select(Encounter).where(Encounter.patient_id == world.patient)):
            db.delete(visit)
        db.commit()
    except Exception:
        db.rollback()
        import pytest

        pytest.skip("this database does not allow removing a visit")
    finally:
        db.close()
    try:
        response = client.post(f"/api/patients/{world.patient}/consents", json=BODY)
        assert response.status_code in (400, 404)
        assert _consents() == []
    finally:
        # The visit is gone but the patient's other records still point at it. Put the demo back, so the
        # PostgreSQL coverage capture (which loads each test's final database into the clinical schema) sees a coherent record.
        from .helpers import ADMIN, SENIOR

        client.headers["X-User-Id"] = ADMIN
        reset = client.post("/api/demo/reset?mode=rehearsal")
        client.headers["X-User-Id"] = SENIOR
        assert reset.status_code == 200, reset.text
