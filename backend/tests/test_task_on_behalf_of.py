"""T2: staff work a task on behalf of the person it is assigned to.

Assignment stays as data (for example "Nurse Priya Shah", a name with no sign-in): the task belongs to
the nurses' queue, so a nurse who signs in (Nurse Anita Rao) works it. The stored assignee fields do not
change and the audit entry names the nurse who acted, with ``on_behalf_of`` set to the assignee. The
senior doctor escalates for the assignee the same way. Admin no longer works or manages tasks, and a
senior doctor does not work another role's task. Overdue escalation is the system's own act and
carries no ``on_behalf_of``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal, utcnow
from app.models import AuditEntry, Task

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, acting_as, user

SENIOR_NAME = "Dr. Arjun Rao"
NURSE_NAME = "Nurse Anita Rao"  # signs in as the nurse
ASSIGNEE = "Nurse Priya Shah"  # a name on the task only; the nurses' queue owns it
PHARMACIST_NAME = "Pharmacist Dev Patel"
REASON = "Reopened for a repeat check"
ROOT = Path(__file__).resolve().parents[2]


def _make(client, owner: str | None = ASSIGNEE, **body) -> dict:
    """The senior doctor (the default test user) creates and assigns the task."""
    payload = {"title": "On behalf task", **body}
    if owner is not None:
        payload["owner"] = owner
    response = client.post("/api/tasks", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _insert(status: str, assigned_to: str | None, tid: str, assignee_role: str | None = "nurse") -> str:
    db = SessionLocal()
    try:
        db.add(
            Task(
                id=tid,
                patient_id="pat_ravi",
                encounter_id="enc_ipd_1",
                title="On behalf inserted task",
                status=status,
                priority="normal",
                owner=assigned_to,
                assigned_to=assigned_to,
                assignee_role=assignee_role,
                due_at=utcnow(),
                created_at=utcnow(),
            )
        )
        db.commit()
        return tid
    finally:
        db.close()


def _row(task_id: str) -> dict:
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        return {
            "status": task.status,
            "assigned_to": task.assigned_to,
            "owner": task.owner,
            "acknowledged_by": task.acknowledged_by,
            "level": task.escalation_level or 0,
        }
    finally:
        db.close()


def _audit(task_id: str, action: str | None = None) -> list[AuditEntry]:
    db = SessionLocal()
    try:
        rows = list(db.scalars(select(AuditEntry).where(AuditEntry.entity_id == task_id).order_by(AuditEntry.created_at)))
        for row in rows:
            db.expunge(row)
        return [r for r in rows if action is None or r.action == action]
    finally:
        db.close()


def _ack(client, task_id: str, route: str, who: str = NURSE):
    if route == "post":
        return client.post(f"/api/tasks/{task_id}/acknowledge", headers=user(who))
    return client.patch(f"/api/tasks/{task_id}", json={"status": "acknowledged"}, headers=user(who))


def _on_behalf(entry: AuditEntry, who: str = ASSIGNEE, actor: str = NURSE_NAME) -> None:
    assert entry.actor_name == actor
    assert entry.meta["on_behalf_of"] == who
    assert entry.after["on_behalf_of"] == who


# ---------------- acknowledge ----------------

@pytest.mark.parametrize("route", ["post", "patch"])
def test_a_nurse_acknowledges_a_task_assigned_to_the_nurses_queue(client, route):
    task = _make(client)
    assert task["assignee_role"] == "nurse"
    response = _ack(client, task["id"], route)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "acknowledged"
    assert response.json()["acknowledged_by"] == ASSIGNEE
    row = _row(task["id"])
    assert row["acknowledged_by"] == ASSIGNEE
    assert row["assigned_to"] == ASSIGNEE and row["owner"] == ASSIGNEE
    entries = _audit(task["id"], "task_acknowledged")
    assert len(entries) == 1
    _on_behalf(entries[0])


@pytest.mark.parametrize("route", ["post", "patch"])
@pytest.mark.parametrize("who", [ADMIN, SENIOR])
def test_admin_and_the_senior_doctor_cannot_work_a_nurses_task(client, route, who):
    task = _make(client)
    response = _ack(client, task["id"], route, who)
    assert response.status_code == 403, response.text
    assert _row(task["id"])["status"] == "accepted"
    assert _audit(task["id"], "task_acknowledged") == []


def test_an_actor_in_the_body_is_ignored(client):
    task = _make(client)
    response = client.post(f"/api/tasks/{task['id']}/acknowledge", json={"actor": "Someone Else"}, headers=user(NURSE))
    assert response.status_code == 200
    assert response.json()["acknowledged_by"] == ASSIGNEE
    entry = _audit(task["id"], "task_acknowledged")[0]
    assert entry.actor_name == NURSE_NAME


def test_the_assignee_name_is_data_for_any_name(client):
    task = _make(client)
    assert client.post(f"/api/tasks/{task['id']}/assign", json={"assigned_to": "Nurse Kavya Iyer"}).status_code == 200
    response = client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(NURSE))
    assert response.status_code == 200
    assert response.json()["acknowledged_by"] == "Nurse Kavya Iyer"
    _on_behalf(_audit(task["id"], "task_acknowledged")[0], "Nurse Kavya Iyer")


def test_a_name_outside_the_clinical_roles_is_worked_by_the_senior_for_them(client):
    task = _make(client)
    assigned = client.post(f"/api/tasks/{task['id']}/assign", json={"assigned_to": PHARMACIST_NAME})
    assert assigned.status_code == 200
    assert assigned.json()["assigned_to"] == PHARMACIST_NAME
    assert assigned.json()["assignee_role"] is None
    assert _row(task["id"])["assigned_to"] == PHARMACIST_NAME
    # No clinical role owns it, so only the task manager (senior doctor) works it, on the pharmacist's behalf.
    for who in (NURSE, JUNIOR, ADMIN):
        assert client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(who)).status_code == 403
    response = client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(SENIOR))
    assert response.status_code == 200, response.text
    assert response.json()["acknowledged_by"] == PHARMACIST_NAME
    _on_behalf(_audit(task["id"], "task_acknowledged")[0], PHARMACIST_NAME, actor=SENIOR_NAME)
    done = client.patch(f"/api/tasks/{task['id']}", json={"status": "completed"}, headers=user(SENIOR))
    assert done.status_code == 200 and done.json()["status"] == "completed"


def test_a_task_assigned_to_the_actor_is_not_on_behalf_of_anyone(client):
    task = _make(client, owner=SENIOR_NAME)  # the senior doctor's own task
    response = client.post(f"/api/tasks/{task['id']}/acknowledge")
    assert response.status_code == 200
    assert response.json()["acknowledged_by"] == SENIOR_NAME
    entry = _audit(task["id"], "task_acknowledged")[0]
    assert entry.actor_name == SENIOR_NAME
    assert "on_behalf_of" not in entry.meta and "on_behalf_of" not in entry.after
    assert client.patch(f"/api/tasks/{task['id']}", json={"status": "completed"}).status_code == 200
    done = _audit(task["id"], "task_status_changed")[0]
    assert "on_behalf_of" not in done.meta and "on_behalf_of" not in done.after


# ---------------- complete and other status changes ----------------

def test_a_nurse_completes_a_task_for_the_assignee(client):
    task = _make(client)
    with acting_as(client, NURSE):
        assert client.post(f"/api/tasks/{task['id']}/acknowledge").status_code == 200
        response = client.patch(f"/api/tasks/{task['id']}", json={"status": "completed"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["acknowledged_by"] == ASSIGNEE
    row = _row(task["id"])
    assert row["assigned_to"] == ASSIGNEE and row["acknowledged_by"] == ASSIGNEE
    entry = _audit(task["id"], "task_status_changed")[0]
    _on_behalf(entry)
    assert entry.after["status"] == "completed"
    assert entry.after["completed_by"] == ASSIGNEE


@pytest.mark.parametrize("new_status", ["in_progress", "cancelled"])
def test_starting_or_cancelling_carries_on_behalf_of(client, new_status):
    task = _make(client)
    with acting_as(client, NURSE):
        assert client.post(f"/api/tasks/{task['id']}/acknowledge").status_code == 200
        body = {"status": new_status, "reason": "No longer clinically needed"}  # a reason is needed to cancel (D-AZ-10)
        assert client.patch(f"/api/tasks/{task['id']}", json=body).status_code == 200
    entry = _audit(task["id"], "task_status_changed")[0]
    _on_behalf(entry)
    assert "completed_by" not in entry.after


# ---------------- escalate and reopen ----------------

def test_the_senior_doctor_escalates_for_the_assignee(client):
    task = _make(client)
    assert client.post(f"/api/tasks/{task['id']}/escalate", json={"reason": "Bed needed urgently"}, headers=user(NURSE)).status_code == 403
    assert client.post(f"/api/tasks/{task['id']}/escalate", json={"reason": "Bed needed urgently"}, headers=user(ADMIN)).status_code == 403
    response = client.post(f"/api/tasks/{task['id']}/escalate", json={"reason": "Bed needed urgently"})
    assert response.status_code == 200, response.text
    assert response.json()["escalation_level"] == 1
    assert _row(task["id"])["assigned_to"] == ASSIGNEE
    entry = _audit(task["id"], "task_escalated")[0]
    _on_behalf(entry, actor=SENIOR_NAME)
    assert entry.after["kind"] == "manual" and entry.after["escalation_level"] == 1


def test_a_nurse_reopens_a_completed_task_for_the_assignee(client):
    task = _make(client)
    tid = task["id"]
    client.headers["X-User-Id"] = NURSE
    assert client.post(f"/api/tasks/{tid}/acknowledge").status_code == 200
    assert client.patch(f"/api/tasks/{tid}", json={"status": "completed"}).status_code == 200
    response = client.post(f"/api/tasks/{tid}/reopen", json={"reason": REASON})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["acknowledged_by"] is None
    assert body["assigned_to"] == ASSIGNEE
    entry = _audit(tid, "task_reopened")[0]
    _on_behalf(entry)
    assert entry.meta["reason"] == REASON and entry.after["reason"] == REASON
    assert entry.before["acknowledged_by"] == ASSIGNEE


def test_the_whole_path_is_the_nurse_acting_and_the_assignee_named(client):
    tid = _make(client)["id"]
    client.headers["X-User-Id"] = NURSE
    assert client.post(f"/api/tasks/{tid}/acknowledge").status_code == 200
    assert client.patch(f"/api/tasks/{tid}", json={"status": "in_progress"}).status_code == 200
    assert client.patch(f"/api/tasks/{tid}", json={"status": "completed"}).status_code == 200
    assert client.post(f"/api/tasks/{tid}/reopen", json={"reason": REASON}).status_code == 200
    assert client.post(f"/api/tasks/{tid}/acknowledge").status_code == 200
    entries = _audit(tid)
    actions = [e.action for e in entries]
    assert actions[0] == "task_created"
    assert entries[0].actor_name == SENIOR_NAME  # the senior doctor created and assigned it
    for action in ("task_acknowledged", "task_status_changed", "task_reopened"):
        assert action in actions
    for entry in entries[1:]:
        assert entry.actor_name == NURSE_NAME
        assert entry.meta["on_behalf_of"] == ASSIGNEE
    assert _row(tid)["assigned_to"] == ASSIGNEE
    assert _row(tid)["acknowledged_by"] == ASSIGNEE


# ---------------- what still refuses ----------------

@pytest.mark.parametrize("route", ["post", "patch"])
def test_an_unassigned_task_is_still_a_400(client, route):
    # In the nurses' queue, but given to no named person yet.
    tid = _insert("accepted", None, f"tsk_obo_unassigned_{route}")
    response = _ack(client, tid, route)
    assert response.status_code == 400, response.text
    assert "Assign" in response.json()["detail"]
    assert _row(tid)["status"] == "accepted" and _row(tid)["acknowledged_by"] is None


@pytest.mark.parametrize("status", ["proposed", "acknowledged", "in_progress", "completed", "cancelled"])
def test_acknowledging_from_the_wrong_state_is_still_a_409(client, status):
    tid = _insert(status, ASSIGNEE, f"tsk_obo_state_{status}")
    response = client.post(f"/api/tasks/{tid}/acknowledge", headers=user(NURSE))
    assert response.status_code == 409, response.text
    assert status in response.json()["detail"]
    assert _row(tid)["status"] == status
    assert _row(tid)["acknowledged_by"] is None
    assert _audit(tid, "task_acknowledged") == []


def test_other_bad_transitions_are_still_a_409(client):
    task = _make(client)
    client.headers["X-User-Id"] = NURSE
    refused = client.patch(f"/api/tasks/{task['id']}", json={"status": "completed"})
    assert refused.status_code == 409
    assert _row(task["id"])["status"] == "accepted"
    assert _audit(task["id"], "task_status_changed") == []
    not_closed = client.post(f"/api/tasks/{task['id']}/reopen", json={"reason": REASON})
    assert not_closed.status_code == 409


# ---------------- overdue escalation is the system's act ----------------

def test_overdue_escalation_is_still_the_engine_with_no_on_behalf_of(client):
    late = _make(client, due_in_hours=-9)["id"]
    response = client.post("/api/tasks/escalations/run")
    assert response.status_code == 200
    assert late in [t["id"] for t in response.json()["escalated"]]
    assert _row(late)["level"] == 2
    entries = _audit(late, "task_escalated")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.actor_type == "system"
    assert entry.actor_name == "Escalation engine"
    assert entry.after["kind"] == "automatic"
    assert "on_behalf_of" not in entry.meta and "on_behalf_of" not in entry.after
    client.post("/api/tasks/escalations/run")
    assert len(_audit(late, "task_escalated")) == 1


# ---------------- F14 Open-record button (no frontend runner: static checks) ----------------

def _frontend(*parts: str) -> str:
    path = ROOT.joinpath("frontend", *parts)
    if not path.exists():
        pytest.skip(f"frontend source not present: {path}")
    return path.read_text()


def test_open_record_button_is_disabled_for_a_record_that_is_not_browsable():
    source = _frontend("src", "features", "f14", "OpenRecordButton.tsx")
    assert "browsable" in source
    assert "browsable?: boolean" in source and "browsable = true" in source
    assert "browsable === false" in source
    assert "disabled" in source and "title=" in source
    assert "session.setPatient(patientId)" in source  # the open path is unchanged
    assert source.index("browsable === false") < source.index("session.setPatient")


def test_the_dashboard_row_type_declares_browsable_as_optional():
    source = _frontend("src", "types.ts")
    block = source[source.index("export type HospitalDashboard"):]
    block = block[: block.index("claim?: {")]
    assert "browsable?: boolean;" in block
