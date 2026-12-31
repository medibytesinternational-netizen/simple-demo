"""AZ-10: tasks given to registered staff by user id (name and role from the staff directory; external names and
role-based working unchanged). D-AZ-14: password re-entry before discharge signing and medicine orders, off until
clinical approval (REAUTH_CLINICAL_SIGNING)."""

from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditEntry, StaffUser, Task
from app.services import auth, identity

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user
from .test_az02_two_hospitals import B_SENIOR, other_hospital  # noqa: F401 (fixture)
from .test_phase2_mfa_and_accounts import CSRF, browser, events, reauth, signed_in  # noqa: F401 (fixtures)

PATIENT = {"X-Patient-Id": identity.DEFAULT_PATIENT_ID}
ORDER = {"action": "start", "drug": "Paracetamol", "dose": "500 mg", "route": "PO", "reason": "Pain control for the patient"}


def _audit(task_id: str, action: str) -> AuditEntry:
    with SessionLocal() as db:
        return db.scalars(select(AuditEntry).where(AuditEntry.entity_id == task_id, AuditEntry.action == action)).one()


def _tasks() -> int:
    with SessionLocal() as db:
        return db.query(Task).count()


# --- AZ-10 ------------------------------------------------------------------------------------------------------

def test_a_task_given_by_user_id_takes_name_and_role_from_the_directory(client):
    task = client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": NURSE}).json()
    nurse = identity.DIRECTORY[NURSE]
    assert (task["assigned_user_id"], task["assigned_to"], task["owner"], task["assignee_role"]) == (
        NURSE, nurse.name, nurse.name, "nurse")
    assert _audit(task["id"], "task_created").after["assigned_user_id"] == NURSE


@pytest.mark.parametrize("body", [
    {"assignee_user_id": "u_nobody"},
    {"assignee_user_id": ""},
    {"assignee_user_id": identity.SYSTEM_ROLE},
    {"assignee_user_id": NURSE, "owner": "Dr. Kiran Patel"},
    {"assignee_user_id": NURSE, "assignee_role": "junior_doctor"},
])
def test_unknown_staff_and_a_name_or_role_that_disagrees_are_refused(client, body):
    before = _tasks()
    response = client.post("/api/tasks", json={"title": "Check drain", **body})
    assert response.status_code == 400, response.text
    assert _tasks() == before


def test_matching_name_and_role_with_the_id_are_accepted(client):
    nurse = identity.DIRECTORY[NURSE]
    response = client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": NURSE, "owner": nurse.name,
                                               "assignee_role": "nurse"})
    assert response.status_code == 200 and response.json()["assigned_user_id"] == NURSE


def test_an_external_name_is_still_accepted_and_worked_by_the_task_manager(client):
    task = client.post("/api/tasks", json={"title": "Dispense", "owner": "Pharmacist Lee"}).json()
    assert (task["assigned_user_id"], task["assigned_to"], task["assignee_role"]) == (None, "Pharmacist Lee", None)
    assert client.post(f"/api/tasks/{task['id']}/acknowledge").status_code == 200  # the Senior, as before


def test_working_stays_role_based(client):
    """No new restriction: the assignee's role works the task, another role does not (403, as before)."""
    task = client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": NURSE}).json()
    assert client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(JUNIOR)).status_code == 403
    assert client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(NURSE)).status_code == 200


def test_reassigning_by_id_by_name_and_unassigning(client):
    task = client.post("/api/tasks", json={"title": "Review", "owner": "Pharmacist Lee"}).json()
    url = f"/api/tasks/{task['id']}/assign"
    by_id = client.post(url, json={"assignee_user_id": JUNIOR}).json()
    assert (by_id["assigned_user_id"], by_id["assigned_to"], by_id["assignee_role"]) == (
        JUNIOR, identity.DIRECTORY[JUNIOR].name, "junior_doctor")
    with SessionLocal() as db:
        entry = db.scalars(select(AuditEntry).where(AuditEntry.entity_id == task["id"], AuditEntry.action == "task_assigned")).one()
    assert entry.after == {"assigned_to": identity.DIRECTORY[JUNIOR].name, "assigned_user_id": JUNIOR}
    admin = client.post(url, json={"assignee_user_id": ADMIN}).json()  # staff outside the task roles: no role, as by name
    assert (admin["assigned_user_id"], admin["assignee_role"]) == (ADMIN, None)
    by_name = client.post(url, json={"assigned_to": "Pharmacist Lee"}).json()
    assert (by_name["assigned_user_id"], by_name["assignee_role"]) == (None, None)
    cleared = client.post(url, json={"assigned_to": ""}).json()
    assert (cleared["assigned_user_id"], cleared["assigned_to"]) == (None, None)
    assert client.post(url, json={"assignee_user_id": "u_nobody"}).status_code == 400


def test_only_task_managers_assign(client):
    for staff in (JUNIOR, NURSE, ADMIN):
        assert client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": NURSE},
                           headers=user(staff)).status_code == 403
        assert client.get("/api/task-assignees", headers=user(staff)).status_code == 403


def test_the_form_lists_active_task_staff_of_this_hospital_from_the_server(client):
    staff = client.get("/api/task-assignees").json()["staff"]
    expected = [{"id": u.id, "name": u.name, "role": u.role} for u in identity.USERS if u.role in identity.TASK_ROLES]
    assert staff == expected and {s["id"] for s in staff} >= {SENIOR, JUNIOR, NURSE}
    assert ADMIN not in {s["id"] for s in staff}  # the Admin works no tasks
    assert all(set(s) == {"id", "name", "role"} for s in staff)  # nothing more than the form needs


@pytest.fixture()
def inactive_nurse(client):
    from app.services.auth import ensure_staff_row

    with SessionLocal() as db:
        ensure_staff_row(db, identity.DIRECTORY[NURSE])
        db.get(StaffUser, NURSE).is_active = False
        db.commit()
    try:
        yield NURSE
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, NURSE).is_active = True
            db.commit()
        identity.load_database_users()


def test_inactive_staff_are_neither_listed_nor_assignable(client, inactive_nurse):
    before = _tasks()
    assert client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": inactive_nurse}).status_code == 400
    assert _tasks() == before
    task = client.post("/api/tasks", json={"title": "Review", "owner": "Pharmacist Lee"}).json()
    assert client.post(f"/api/tasks/{task['id']}/assign", json={"assignee_user_id": inactive_nurse}).status_code == 400
    assert inactive_nurse not in {s["id"] for s in client.get("/api/task-assignees").json()["staff"]}


@pytest.mark.skipif(not (settings.database_url.startswith("postgresql") and settings.clinical_pg_schema),
                    reason="two hospitals need the clinical PostgreSQL schema (tenants table)")
def test_another_hospitals_staff_are_neither_listed_nor_assignable(client, other_hospital):
    identity.load_database_users()
    before = _tasks()
    assert client.post("/api/tasks", json={"title": "Check drain", "assignee_user_id": B_SENIOR}).status_code == 400
    assert _tasks() == before
    listed = {s["id"]: s["name"] for s in client.get("/api/task-assignees").json()["staff"]}
    assert B_SENIOR not in listed and listed[SENIOR] == identity.DIRECTORY[SENIOR].name != f"B {SENIOR}"


# --- D-AZ-14 ----------------------------------------------------------------------------------------------------

@pytest.fixture()
def signing_reauth(monkeypatch):
    monkeypatch.setattr(auth, "settings", dataclasses.replace(settings, reauth_clinical_signing="on"))


def _order(page):
    return page.post("/api/medications/orders", json=ORDER, headers={**CSRF, **PATIENT})


def test_off_by_default_orders_need_no_password(browser):
    assert settings.reauth_clinical_signing == "off"
    assert _order(signed_in(browser, SENIOR)).status_code == 200


def test_when_on_a_medicine_order_needs_a_recent_password(browser, signing_reauth, monkeypatch):
    page = signed_in(browser, SENIOR)
    refused = _order(page)
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"
    assert reauth(page).status_code == 200
    assert _order(page).status_code == 200
    real_now = auth._now
    monkeypatch.setattr(auth, "_now", lambda: real_now() + auth.timedelta(seconds=auth.REAUTH_SECONDS + 1))
    assert _order(page).status_code == 403  # five minutes later it is asked for again


def test_when_on_the_role_check_still_comes_first(browser, signing_reauth):
    page = signed_in(browser, JUNIOR)  # Junior may not order (D-AZ-12): refused by role, never offered a password
    response = _order(page)
    assert response.status_code == 403 and response.headers.get(auth.REAUTH_HEADER) is None


def test_a_wrong_password_is_refused_and_logged(browser, signing_reauth, events):
    page = signed_in(browser, SENIOR)
    assert reauth(page, "not-the-password-1").status_code == 400
    assert [e for e in events() if e["event"] == "reauth_failed" and e["account"] == SENIOR and e["status"] == 400]
    assert "not-the-password-1" not in str(events())
    assert _order(page).status_code == 403


def test_when_on_discharge_signing_needs_a_recent_password_then_the_usual_checks_run(browser, signing_reauth):
    page = signed_in(browser, SENIOR)
    draft = page.post("/api/discharge/generate", headers={**CSRF, **PATIENT}).json()["draft"]
    url = f"/api/drafts/{draft['id']}/approve"
    refused = page.post(url, json={}, headers={**CSRF, **PATIENT})
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"
    assert reauth(page).status_code == 200
    signed = page.post(url, json={}, headers={**CSRF, **PATIENT})
    # Past the password: the rehearsal record's open alerts and tasks still stop the signature without an override.
    assert signed.status_code == 409 and "open tasks" in signed.json()["detail"]


def test_the_setting_rejects_junk():
    from app.config import startup_problems

    problems = startup_problems(dataclasses.replace(settings, reauth_clinical_signing="yes"), under_pytest=True)
    assert any("REAUTH_CLINICAL_SIGNING" in p for p in problems)
