"""AUD-11: a long stay full of device readings must not push orders, labs and notes out of what the rules read."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import SessionLocal, utcnow
from app.models import Encounter, Patient
from app.services import identity, timeline
from app.services.approval.f09_discharge import discharge_readiness
from app.services.rules import _findings
from .helpers import ADMIN, NURSE, inject_event, inject_lab, user

PATIENT, ENCOUNTER = "pat_ravi", "enc_ipd_1"
READINGS = 1100  # more than the old window of 1000


@pytest.fixture()
def long_stay(client):
    """Rehearsal data, plus a metformin order and an old eGFR, then 1100 newer device readings."""
    start = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    inject_event(type="med_order", title="Metformin", payload={"drug": "Metformin", "dose": "500 mg", "kind": "inpatient", "status": "active"}, occurred_at=start - timedelta(hours=2))
    inject_lab("eGFR", "<15", "mL/min/1.73m2", "> 90", "low", start - timedelta(hours=1))
    tokens = identity.set_context(ADMIN, None)
    db = SessionLocal()
    try:
        for minute in range(READINGS):
            when = start + timedelta(minutes=minute)
            timeline.add_event(
                db,
                patient_id=PATIENT,
                encounter_id=ENCOUNTER,
                type="device_reading",
                title="HR",
                payload={"category": "vitals", "label": "Heart rate", "value": "80", "unit": "bpm", "recorded_at": when.isoformat(), "device": "mon1"},
                source="device_feed",
                author_type="system",
                occurred_at=when,
            )
        db.commit()
    finally:
        db.close()
        identity.reset_context(tokens)
    return start


def _session():
    db = SessionLocal()
    patient, encounter = db.get(Patient, PATIENT), db.get(Encounter, ENCOUNTER)
    return db, patient, encounter


def test_old_window_really_hid_the_order(long_stay):
    """The setup is meaningful: the newest 1000 events alone no longer contain the order."""
    db, patient, encounter = _session()
    try:
        newest = timeline.list_events(db, patient.id, encounter.id, approved_only=True, limit=1000)
        assert "med_order" not in {e.type for e in newest if (e.payload or {}).get("drug") == "Metformin"}
    finally:
        db.close()


def test_list_events_keeps_every_other_event_and_caps_only_device_readings(long_stay):
    db, patient, encounter = _session()
    try:
        events = timeline.list_events(db, patient.id, encounter.id, approved_only=True, device_limit=1000)
        readings = [e for e in events if e.type == "device_reading"]
        assert len(readings) == 1000
        newest_first = [e.occurred_at for e in readings]
        assert newest_first == sorted(newest_first, reverse=True)
        everything = timeline.list_events(db, patient.id, encounter.id, approved_only=True, limit=100000)
        assert {e.id for e in events if e.type != "device_reading"} == {e.id for e in everything if e.type != "device_reading"}
        # the newest readings are the ones kept
        assert min(e.occurred_at for e in readings) > min(e.occurred_at for e in everything if e.type == "device_reading")
        assert [e.occurred_at for e in events] == sorted((e.occurred_at for e in events), reverse=True)
    finally:
        db.close()


def test_default_window_of_other_callers_is_unchanged(long_stay):
    db, patient, encounter = _session()
    try:
        assert len(timeline.list_events(db, patient.id, encounter.id)) == 300
        assert len(timeline.list_events(db, patient.id, encounter.id, limit=5)) == 5
    finally:
        db.close()


def test_the_prefetch_path_gives_the_same_answer(long_stay):
    db, patient, encounter = _session()
    try:
        direct = timeline.list_events(db, patient.id, encounter.id, approved_only=True, device_limit=1000)
        with timeline.prefetched(db):
            cached = timeline.list_events(db, patient.id, encounter.id, approved_only=True, device_limit=1000)
        # Same events, newest first. Events with the very same time have no defined order in SQL, so compare the times in order
        # and the ids as a set (PostgreSQL breaks such ties differently from the in-memory path).
        assert [e.occurred_at for e in cached] == [e.occurred_at for e in direct]
        assert {e.id for e in cached} == {e.id for e in direct} and len(cached) == len(direct)
    finally:
        db.close()


def test_state_still_sees_the_order_and_the_lab(long_stay):
    db, patient, encounter = _session()
    try:
        state = timeline.get_state(db, patient, encounter)
        assert "metformin" in {m["drug"].lower() for m in state["active_meds"]}
        assert "egfr" in {lab["name"].lower() for lab in state["latest_labs"]}
        assert len(state["icu_entries"]) == 1000  # the trend list is still a window
    finally:
        db.close()


def test_the_metformin_rule_still_fires_after_a_long_stay(long_stay):
    db, patient, encounter = _session()
    try:
        state = timeline.get_state(db, patient, encounter)
        assert any(f.rule_id == "R1" for f in _findings(db, patient, encounter, state))
    finally:
        db.close()


def test_discharge_readiness_still_sees_the_admission_note(long_stay):
    db, patient, encounter = _session()
    try:
        items = {item["key"]: item["present"] for item in discharge_readiness(db, patient, encounter)["items"]}
        assert items.get("admission_note") is True
    finally:
        db.close()


def test_a_reading_older_than_the_window_is_still_seen_as_a_duplicate(long_stay, client):
    start = long_stay
    body = {
        "encounter_id": ENCOUNTER,
        "category": "vitals",
        "label": "Heart rate",
        "value": "80",
        "unit": "bpm",
        "device": "mon1",
        "recorded_at": start.isoformat(),  # the oldest of the 1100
    }
    response = client.post("/api/icu/readings", json=body, headers=user(NURSE))
    assert response.status_code == 200, response.text
    assert response.json()["duplicate"] is True
