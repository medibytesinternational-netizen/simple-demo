"""Record times are hospital wall time (Asia/Kolkata) whatever the server's own timezone, and messages
to the hospital system state that offset (+05:30).

The server is simulated as running on UTC, as a Railway container does: its local clock reads 13:00
when it is 18:30 at the hospital. Nothing here depends on the test machine's timezone or on TZ.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import clock
from app.config import settings
from app.db import SessionLocal
from app.integrations import outbox
from app.models import Patient
from app.services.discharge_form import when

from .helpers import ADMIN, ASTHMA, user
from .test_s17_integration import approve_referral, messages, mock  # noqa: F401  (mock is a fixture)

INSTANT = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)  # 18:30 in Asia/Kolkata
HOSPITAL_WALL = datetime(2026, 12, 15, 18, 30, 0)


class _UtcServer(datetime):
    """datetime whose local clock is UTC (no tz given) and which converts correctly when asked."""

    @classmethod
    def now(cls, tz=None):
        return INSTANT.replace(tzinfo=None) if tz is None else INSTANT.astimezone(tz)


@pytest.fixture()
def utc_server_real_clock(monkeypatch):
    monkeypatch.setattr(clock, "settings", dataclasses.replace(settings, clock_mode="real"))
    monkeypatch.setattr(clock, "datetime", _UtcServer)


def test_the_real_clock_gives_hospital_time_on_a_utc_server(utc_server_real_clock):
    assert _UtcServer.now() == datetime(2026, 12, 15, 13, 0)  # what the old code returned
    assert clock.now() == HOSPITAL_WALL


def test_a_server_generated_record_is_stamped_in_hospital_time(client, utc_server_real_clock):
    response = client.post("/api/patients", json={"name": "Priya Nair", "age": 34, "sex": "Female",
                                                  "allergies": ["Penicillin - rash"]}, headers=user(ADMIN))
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        patient = db.scalars(select(Patient).where(Patient.name == "Priya Nair")).one()
    assert patient.created_at == HOSPITAL_WALL


def test_a_signed_note_carries_the_hospital_time_of_signing(client, utc_server_real_clock):
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "t"})
    draft = client.post("/api/notes/generate", json={"feature": "F1", "transcript": ASTHMA}).json()["draft"]
    response = client.post(f"/api/drafts/{draft['id']}/approve", json={})
    assert response.status_code == 200, response.text
    assert response.json()["event"]["approved_at"].startswith("2026-12-15T18:30:00")


def test_a_message_to_the_hospital_system_states_the_plus_0530_offset(client, mock, utc_server_real_clock):  # noqa: F811
    approve_referral(client)
    stamp = messages()[0].payload["authoredOn"]
    assert stamp.startswith("2026-12-15T18:30:00") and stamp.endswith("+05:30")
    assert datetime.fromisoformat(stamp) == INSTANT  # the receiver reads the true moment


def test_an_investigation_request_states_the_offset_too(utc_server_real_clock):
    with SessionLocal() as db:
        patient = db.get(Patient, "pat_ravi")
        resource = outbox.investigation_service_request({"study": "CBC"}, patient, "Dr. Arjun Rao", "evt_test")
    assert datetime.fromisoformat(resource["authoredOn"]) == INSTANT


def test_the_demo_clock_also_sends_a_true_offset():
    """With the demo clock the stamp is the scenario time, still stated as hospital time, never as UTC."""
    stamp = outbox._stamp()
    assert stamp.endswith("+05:30") and not stamp.endswith("Z")
    assert abs(datetime.fromisoformat(stamp).replace(tzinfo=None) - clock.now()) < timedelta(seconds=5)


@pytest.mark.parametrize("value, shown", [
    ("2026-12-15T18:30:00", "15 Dec 2026, 18:30"),  # hospital wall time stays as it is
    ("2026-12-15T13:00:00Z", "15 Dec 2026, 18:30"),  # UTC is converted, not read as local
    ("2026-12-15T18:30:00+05:30", "15 Dec 2026, 18:30"),
    ("not a time", "not a time"),
])
def test_the_discharge_form_shows_hospital_time(value, shown):
    assert when(value) == shown
