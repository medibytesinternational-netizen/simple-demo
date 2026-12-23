"""Staff roles: Admin (role id ``doctor``) runs the hospital without clinical sign-off; the senior
doctor, junior doctor and nurse do the clinical work (the full matrix is in test_role_permissions.py).

``ingest`` belongs to the hospital system link, which is not a person and is chosen by
``X-System-Id`` on the ingest routes only.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.db import SessionLocal, utcnow
from app.models import Task
from app.services import identity

from .helpers import ADMIN, NURSE, SENIOR, SYSTEM, user

REMOVED = ["u_dev", "u_billing", "u_mgmt", "u_hms"]
ROUTES = Path(identity.__file__).resolve().parents[1] / "routes"
SHELL = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Shell.tsx"
NURSE_NAME = "Nurse Anita Rao"


def test_users_are_the_admin_and_three_clinical_roles(client):
    # Naming no one is refused (fail closed); the list is read as the Admin.
    assert client.get("/api/users", headers={"X-User-Id": ""}).status_code == 401
    body = client.get("/api/users", headers={"X-User-Id": "u_meera"}).json()
    assert [u["id"] for u in body["users"]] == ["u_meera", "u_arjun", "u_kiran", "u_anita"]
    assert [u["role"] for u in body["users"]] == ["doctor", "senior_doctor", "junior_doctor", "nurse"]
    assert body["users"][0]["name"] == "Dr. Meera Shah"
    assert body["acting"]["id"] == "u_meera"
    assert body["users"][0]["home"] == "/dashboard"


@pytest.mark.parametrize("user_id", [*REMOVED, "u_nobody", "sys_hms"])
def test_an_unknown_or_removed_user_id_is_rejected(client, user_id):
    headers = {"X-User-Id": user_id}
    assert 400 <= client.get("/api/meta", headers=headers).status_code < 500
    assert 400 <= client.post("/api/tasks", json={"title": "Nope"}, headers=headers).status_code < 500
    assert [t for t in client.get("/api/tasks").json()["tasks"] if t["title"] == "Nope"] == []


def test_admin_holds_only_the_hospital_actions(client):
    me = client.get("/api/meta", headers=user(ADMIN)).json()
    assert me["user"]["role"] == "doctor"
    assert set(me["allowed_actions"]) == {
        "register_patient", "revenue_work", "buy_credits", "view_audit", "reset_workspace", "view_dashboard", "view_insights",
        "progress_report", "upload_document", "records_request", "manage_accounts",
    }
    roles = set().union(*identity.PERMISSIONS.values())
    assert roles == {"doctor", "senior_doctor", "junior_doctor", "nurse", identity.SYSTEM_ROLE}
    assert identity.PERMISSIONS["ingest"] == {identity.SYSTEM_ROLE}
    assert identity.PERMISSIONS["run_rules"] == {identity.SYSTEM_ROLE}


def test_roles_machinery_for_billing_is_gone():
    assert not hasattr(identity, "BILLING_FEATURES")
    assert not hasattr(identity, "require_feature_role")
    for path in ROUTES.glob("*.py"):
        text = path.read_text()
        assert "require_feature_role" not in text and "BILLING_FEATURES" not in text, path.name
    assert callable(identity.require("approve_draft"))


def test_each_piece_of_work_is_done_by_its_role_and_not_by_admin(fresh):
    client = fresh
    assert client.post("/api/tasks", json={"title": "Nurse-style task"}, headers=user(ADMIN)).status_code == 403
    assert client.post("/api/tasks", json={"title": "Nurse-style task"}, headers=user(SENIOR)).status_code == 200
    assert client.post("/api/revenue/claim-prep/prepare", headers=user(SENIOR)).status_code == 403
    assert client.post("/api/revenue/claim-prep/prepare", headers=user(ADMIN)).status_code == 200
    assert client.post("/api/credits/packs", json={"size": 15000}, headers=user(ADMIN)).status_code == 200
    order = {"action": "start", "drug": "Paracetamol", "dose": "500 mg", "route": "PO", "reason": "Fever on the ward"}
    assert client.post("/api/medications/orders", json=order, headers=user(ADMIN)).status_code == 403
    ordered = client.post("/api/medications/orders", json=order, headers=user(SENIOR))
    assert ordered.status_code == 200, ordered.text
    given_url = f"/api/medications/orders/{ordered.json()['event']['id']}/administrations"
    assert client.post(given_url, json={"status": "given"}, headers=user(SENIOR)).status_code == 403
    given = client.post(given_url, json={"status": "given"}, headers=user(NURSE))
    assert given.status_code == 200, given.text


def test_ingest_belongs_to_the_system_link_not_the_doctor(client):
    body = {"system": "demo-hms", "bundle": {"resourceType": "Patient"}}
    assert client.post("/api/ingest/fhir", json=body).status_code == 403
    assert client.post("/api/ingest/fhir", json=body, headers={"X-User-Id": "u_meera"}).status_code == 403
    assert client.post("/api/ingest/fhir", json=body, headers={"X-System-Id": "sys_nobody"}).status_code == 403
    # With the system actor the request passes the permission check and is judged on its body.
    assert client.post("/api/ingest/fhir", json=body, headers=SYSTEM).status_code == 400
    assert client.post("/api/integrations/outbox/retry").status_code == 403
    assert client.post("/api/integrations/outbox/retry", headers=SYSTEM).status_code == 200


def test_the_system_actor_is_not_a_selectable_user():
    assert "sys_hms" not in identity.DIRECTORY
    assert "sys_hms" in identity.SYSTEM_ACTORS
    with pytest.raises(ValueError):
        identity.set_context("sys_hms", None)


def _insert_completed(assigned_to: str) -> str:
    db = SessionLocal()
    try:
        db.merge(Task(
            id="tsk_sd_completed", patient_id="pat_ravi", encounter_id="enc_ipd_1", title="Done on the ward",
            detail="", status="completed", priority="routine", due_at=utcnow(), owner=assigned_to,
            assigned_to=assigned_to, created_by="test", escalation_level=0,
        ))
        db.commit()
    finally:
        db.close()
    return "tsk_sd_completed"


def test_assignee_names_stay_as_task_data_and_completed_by_follows_the_assignee(client):
    tid = _insert_completed(NURSE_NAME)
    row = next(t for t in client.get("/api/tasks").json()["tasks"] if t["id"] == tid)
    assert row["assigned_to"] == NURSE_NAME
    assert row["completed_by"] == NURSE_NAME
    open_task = client.post("/api/tasks", json={"title": "Open one", "owner": NURSE_NAME}).json()
    assert open_task["assigned_to"] == NURSE_NAME and open_task["completed_by"] is None


def test_overdue_escalation_still_works_with_one_role(client):
    task = client.post("/api/tasks", json={"title": "Late", "owner": NURSE_NAME, "due_in_hours": -6}).json()
    from app import background

    background.run_job("task-escalation")  # the job escalates; reading the board does not (AUD-22)
    listed = {t["id"]: t for t in client.get("/api/tasks").json()["tasks"]}
    assert listed[task["id"]]["escalation_level"] == 1
    assert client.post("/api/tasks/escalations/run").status_code == 200


def test_seeded_assignees_are_still_the_seeded_names(client):
    names = {t["assigned_to"] for t in client.get("/api/tasks").json()["tasks"]}
    assert NURSE_NAME in names


def test_the_header_offers_no_login_choice():
    source = SHELL.read_text()
    assert "user-select" not in source
    assert "Signed in as" not in source
    assert "switchUser" not in source
    assert not re.search(r'"/users"', source)
