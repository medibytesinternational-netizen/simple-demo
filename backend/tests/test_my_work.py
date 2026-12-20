"""GET /api/my-work: the clinician's work across every patient (role dashboards, Junior "My Work" and Nurse "My Shift").

Read only; every part is present only for a role that already holds its permission; rows come from real records.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select

from app.config import settings
from app.db import SessionLocal, engine, utcnow
from app.models import Alert, AuditEntry, Task, TimelineEvent
from app.services.my_work import hospital_day

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user
from .test_phase3_patient_access import world  # noqa: F401  (patient B with records of every kind)

SENIOR_NAME, JUNIOR_NAME, NURSE_NAME = "Dr. Arjun Rao", "Dr. Kiran Patel", "Nurse Anita Rao"


def _get(client, who):
    return client.get("/api/my-work", headers=user(who))


def _task(task_id, patient, encounter, role, name, status="accepted", due_in_hours=-1.0):
    return Task(id=task_id, patient_id=patient, encounter_id=encounter, title=f"{role} task {task_id}", status=status, priority="routine",
                owner=name, assigned_to=name, assignee_role=role, due_at=utcnow() + timedelta(hours=due_in_hours))


def _add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def _ids(rows, key="id"):
    return {row[key] for row in rows}


# ---------------------------------------------------------------- who may call it
def test_nobody_signed_in_is_refused(client):
    client.headers.pop("X-User-Id", None)
    assert client.get("/api/my-work").status_code == 401


def test_the_admin_has_no_work_queue_and_is_refused(client):
    assert _get(client, ADMIN).status_code == 403


def test_each_clinical_role_is_served(client):
    for who in (SENIOR, JUNIOR, NURSE):
        assert _get(client, who).status_code == 200


# ---------------------------------------------------------------- tasks follow the Tasks page rule, across patients
def test_tasks_across_patients_by_role(client, world):  # noqa: F811
    _add(
        _task("tsk_mw_junior_b", world.patient, world.encounter, "junior_doctor", JUNIOR_NAME),
        _task("tsk_mw_nurse_b", world.patient, world.encounter, "nurse", NURSE_NAME),
        _task("tsk_mw_done", world.patient, world.encounter, "nurse", NURSE_NAME, status="completed"),
    )
    senior, junior, nurse = (_get(client, who).json()["tasks"] for who in (SENIOR, JUNIOR, NURSE))
    # The Senior manages every task, in both patients; a finished task is not listed.
    assert {"tsk_a", "tsk_b", "tsk_mw_junior_b", "tsk_mw_nurse_b"} <= _ids(senior)
    assert "tsk_mw_done" not in _ids(senior)
    assert {row["patient_id"] for row in senior} >= {"pat_ravi", world.patient}
    # Junior and Nurse see only what is given to their own role.
    assert _ids(junior) == {"tsk_mw_junior_b"}
    assert "tsk_mw_nurse_b" in _ids(nurse) and not ({"tsk_a", "tsk_b", "tsk_mw_junior_b"} & _ids(nurse))
    assert all(row["assignee_role"] == "junior_doctor" for row in junior)
    assert all(row["assignee_role"] == "nurse" for row in nurse)


def test_task_rows_carry_the_patient_ward_and_bed(client, world):  # noqa: F811
    row = next(r for r in _get(client, SENIOR).json()["tasks"] if r["id"] == "tsk_b")
    assert row["patient_name"] == "Priya Nair" and row["patient_id"] == world.patient
    assert {"mrn", "ward", "bed", "due_at", "is_overdue", "escalation_level", "priority", "status"} <= set(row)
    assert row["is_overdue"] is True  # due in the past, not finished


@pytest.mark.skipif(bool(settings.clinical_pg_schema), reason="the clinical schema's foreign key already forbids a task of an unregistered patient")
def test_a_task_of_a_patient_who_is_not_registered_is_never_listed(client):
    _add(Task(id="tsk_mw_ghost", patient_id="pat_ghost", encounter_id="enc_ghost", title="Ghost", status="accepted", priority="routine",
              owner=SENIOR_NAME, assigned_to=SENIOR_NAME, assignee_role="senior_doctor"))
    try:
        assert "tsk_mw_ghost" not in _ids(_get(client, SENIOR).json()["tasks"])
    finally:
        # Remove the orphan: the PostgreSQL coverage capture loads each test's final database into the clinical schema.
        with SessionLocal() as db:
            db.delete(db.get(Task, "tsk_mw_ghost"))
            db.commit()


# ---------------------------------------------------------------- alerts: the critical one is not for Junior or Nurse
def test_critical_alert_can_be_acknowledged_only_by_a_senior(client, world):  # noqa: F811
    _add(Alert(id="alr_mw_crit", patient_id=world.patient, encounter_id=world.encounter, rule_id="R2", dedupe_key="R2:mw:crit",
               severity="critical", status="open", title="Critical for B", evidence_event_ids=[]))
    flags = {}
    for who in (SENIOR, JUNIOR, NURSE):
        rows = {r["id"]: r for r in _get(client, who).json()["alerts"]}
        flags[who] = (rows["alr_mw_crit"]["can_acknowledge"], rows["alr_b"]["can_acknowledge"])  # critical, warning
    assert flags[SENIOR] == (True, True)
    assert flags[JUNIOR] == (False, True)  # shown for awareness, not actionable
    assert flags[NURSE] == (False, True)


def test_only_open_alerts_are_listed(client, world):  # noqa: F811
    _add(Alert(id="alr_mw_done", patient_id=world.patient, encounter_id=world.encounter, rule_id="R3", dedupe_key="R3:mw:done",
               severity="warning", status="acknowledged", title="Done", evidence_event_ids=[]))
    assert "alr_mw_done" not in _ids(_get(client, SENIOR).json()["alerts"])


# ---------------------------------------------------------------- what each role is given (and never given)
def test_doctors_get_drafts_labs_reports_and_discharges_a_nurse_does_not(client, world):  # noqa: F811
    for who in (SENIOR, JUNIOR):
        body = _get(client, who).json()
        assert {"drafts", "labs", "reports", "discharges"} <= set(body)
        assert "doses_today" not in body
        assert {"drf_b_f1", "drf_b_f2"} <= _ids(body["drafts"])
        assert any(lab["name"] == "Sodium" and lab["flag"] == "low" and lab["patient_id"] == world.patient for lab in body["labs"])
    nurse = _get(client, NURSE).json()
    for part in ("drafts", "labs", "reports", "discharges"):
        assert part not in nurse
    assert "doses_today" in nurse


def test_drafts_listed_are_pending_clinical_drafts_only(client, world):  # noqa: F811
    drafts = _get(client, JUNIOR).json()["drafts"]
    by_id = {d["id"]: d for d in drafts}
    assert "drf_b_f3" not in by_id  # approved
    assert not any(d["feature"] in {"F9", "F12", "F13"} for d in drafts)  # the discharge has its own part; billing is the Admin's
    assert by_id["drf_b_f1"]["patient_name"] == "Priya Nair"


def test_reviewed_labs_are_not_listed(client, world):  # noqa: F811
    labs = _get(client, JUNIOR).json()["labs"]
    event_id = next(lab["event_id"] for lab in labs if lab["name"] == "Sodium")
    assert client.post(f"/api/labs/{event_id}/review", headers={**user(JUNIOR), "X-Patient-Id": world.patient}).status_code == 200
    assert all(lab["event_id"] != event_id for lab in _get(client, JUNIOR).json()["labs"])


# ---------------------------------------------------------------- doses today come from real administration records, on the hospital's day
def _administration(event_id, patient, encounter, created_at):
    return TimelineEvent(id=event_id, patient_id=patient, encounter_id=encounter, type="medication_administration", subtype="given",
                         title="Given", payload={"drug": "X", "status": "given"}, status="approved", source="test", author_type="human",
                         author_name=NURSE_NAME, occurred_at=created_at, created_at=created_at)


def test_doses_today_counts_real_records_of_the_hospital_day(client, world):  # noqa: F811
    start, end = hospital_day(utcnow())
    before = _get(client, NURSE).json()["doses_today"]
    _add(
        _administration("evt_mw_d1", world.patient, world.encounter, start + timedelta(minutes=5)),
        _administration("evt_mw_d2", "pat_ravi", "enc_ipd_1", start + timedelta(hours=3)),
        _administration("evt_mw_early", world.patient, world.encounter, start - timedelta(minutes=5)),  # 23:55 yesterday
        _administration("evt_mw_late", world.patient, world.encounter, end),                              # 00:00 tomorrow
    )
    assert _get(client, NURSE).json()["doses_today"] == before + 2


def test_the_hospital_day_runs_midnight_to_midnight():
    start, end = hospital_day(datetime(2026, 10, 20, 23, 59, 59))
    assert (start, end) == (datetime(2026, 10, 20), datetime(2026, 10, 21))
    assert hospital_day(datetime(2026, 10, 20, 0, 0))[0] == datetime(2026, 10, 20)


# ---------------------------------------------------------------- read only, empty and cheap
def _writes():
    with SessionLocal() as db:
        return (db.scalar(select(func.count(AuditEntry.id))), sorted((t.id, t.status, t.escalation_level or 0) for t in db.scalars(select(Task))))


def test_reading_it_changes_nothing(client, world):  # noqa: F811
    _add(_task("tsk_mw_late", world.patient, world.encounter, "nurse", NURSE_NAME, due_in_hours=-30))  # overdue enough to escalate
    before = _writes()
    for who in (SENIOR, JUNIOR, NURSE, SENIOR):
        assert _get(client, who).status_code == 200
    assert _writes() == before


def test_empty_states_are_empty_lists_and_zero(fresh):
    nurse = fresh.get("/api/my-work", headers=user(NURSE)).json()
    assert nurse["tasks"] == [] or all(t["assignee_role"] == "nurse" for t in nurse["tasks"])
    assert nurse["doses_today"] == 0
    doctor = fresh.get("/api/my-work", headers=user(JUNIOR)).json()
    assert doctor["drafts"] == [] and doctor["labs"] == [] and doctor["reports"] == [] and doctor["discharges"] == []


def test_the_number_of_queries_does_not_grow_with_the_number_of_patients(client, world):  # noqa: F811
    counted = []

    def count(*_):
        counted.append(1)

    def queries():
        counted.clear()
        event.listen(engine, "before_cursor_execute", count)
        try:
            assert _get(client, SENIOR).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(counted)

    few = queries()
    for n in range(4):
        assert client.post("/api/patients", json={"name": f"Extra Patient {n}", "age": 40 + n, "sex": "Male", "allergies": ["None known"]}, headers=user(ADMIN)).status_code == 200
    assert queries() <= few + 2  # a constant handful of reads, not a set per patient
