"""The agreed role-permission split: Admin (role id ``doctor``) runs the hospital without clinical
sign-off; the senior doctor, junior doctor and nurse do the clinical work.

Every action is probed over HTTP as all four roles: a role without the action gets 403, a role with
it gets past the permission check (any other status: the probes use missing ids or empty bodies, so
nothing is written).
"""

from __future__ import annotations

import pytest

from app.db import SessionLocal, utcnow
from app.models import Draft, Task
from app.services import identity

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, generate_note, user
from .helpers import SYSTEM as SYSTEM_LINK

A, S, J, N = "doctor", "senior_doctor", "junior_doctor", "nurse"
SYSTEM = identity.SYSTEM_ROLE

EXPECTED = {
    "register_patient": {A},
    "revenue_work": {A},
    "buy_credits": {A},
    "view_audit": {A},
    "reset_workspace": {A},
    "manage_accounts": {A},
    "review_care_team": {A},
    "view_dashboard": {A, S},
    "view_insights": {A},
    "progress_report": {S, J, N},  # Admin removed (D-AZ-12)
    "consent": {S, J},
    "clinical_draft": {S, J},
    "edit_draft": {S, J},
    "approve_draft": {S},
    "reject_draft": {S},
    "discharge_draft": {S, J},
    "sign_discharge": {S},
    "discharge_report": {S, J},
    "verify_allergy": {S, J},
    "acknowledge_alert": {S, J, N},
    "acknowledge_critical_alert": {S},
    "dismiss_alert": {S},
    "run_rules": {SYSTEM},
    "order_medicine": {S},
    "give_medicine": {N},
    "reconcile": {S, J},
    "resolve_discrepancy": {S, J},
    "review_lab": {S, J},
    "record_reading": {J, N},
    "upload_document": {S, J, N},  # Admin removed (D-AZ-12)
    "confirm_document": {S, J},
    "send_request": {S, J},
    "records_request": {A, S},
    "manage_task": {S},
    "accept_tasks": {S},
    "work_task": {S, J, N},
    "transcribe_voice": {S, J, N},
    "refer": {S},
    "ingest": {SYSTEM},
}

STAFF = {A: ADMIN, S: SENIOR, J: JUNIOR, N: NURSE}

# action -> (method, path, json body) reaching a route guarded by exactly that action.
PROBES = {
    "register_patient": ("post", "/api/patients", {}),
    "revenue_work": ("post", "/api/revenue/claim-prep/prepare", None),
    "buy_credits": ("post", "/api/credits/packs", {}),
    "view_audit": ("get", "/api/audit", None),
    "reset_workspace": ("post", "/api/demo/reset?mode=bogus", None),
    "view_dashboard": ("get", "/api/hospital/dashboard", None),
    "view_insights": ("get", "/api/insights/overview", None),
    "progress_report": ("post", "/api/progress-notes/report?role=bogus", None),
    "consent": ("post", "/api/patients/pat_ravi/consents", {}),
    "clinical_draft": ("post", "/api/icu/flow-sheet/generate?encounter_id=enc_missing", None),
    "discharge_draft": ("post", "/api/discharge/generate", None),
    "discharge_report": ("post", "/api/discharge/report", None),
    "verify_allergy": ("post", "/api/drafts/drf_missing/verify-allergy", {"substance": "Penicillin"}),
    "acknowledge_alert": ("post", "/api/alerts/alr_missing/acknowledge", None),
    "dismiss_alert": ("post", "/api/alerts/alr_missing/dismiss", {}),
    "run_rules": ("post", "/api/alerts/evaluate", None),
    "order_medicine": ("post", "/api/medications/orders", {}),
    "give_medicine": ("post", "/api/medications/orders/evt_missing/administrations", {}),
    "reconcile": ("post", "/api/medications/reconciliation/generate?encounter_id=enc_missing", None),
    "resolve_discrepancy": ("post", "/api/medications/reconciliation/disc_missing/resolve", {}),
    "review_lab": ("post", "/api/labs/evt_missing/review", None),
    "record_reading": ("post", "/api/icu/readings", {}),
    "upload_document": ("post", "/api/documents/upload", None),
    "confirm_document": ("post", "/api/documents/doc_missing/commit", None),
    "send_request": ("post", "/api/investigation-requests/req_missing/export", None),
    "records_request": ("post", "/api/document-requests/req_missing/export", None),
    "manage_task": ("post", "/api/tasks/tsk_missing/escalate", {}),
    "accept_tasks": ("post", "/api/drafts/drf_missing/accept-tasks", {}),
    "work_task": ("post", "/api/tasks/tsk_missing/acknowledge", None),
    "transcribe_voice": ("get", "/api/notes/transcriptions", None),
    "refer": ("get", "/api/referrals/form", None),
    "review_care_team": ("get", "/api/care-team/review", None),
}


def test_the_permission_table_is_the_agreed_one():
    assert identity.PERMISSIONS == EXPECTED


@pytest.mark.parametrize("role", [A, S, J, N])
@pytest.mark.parametrize("action", sorted(PROBES))
def test_each_role_is_refused_exactly_the_actions_it_does_not_hold(client, action, role):
    method, path, body = PROBES[action]
    kwargs = {"headers": user(STAFF[role])}
    if body is not None:
        kwargs["json"] = body
    status = getattr(client, method)(path, **kwargs).status_code
    if role in EXPECTED[action]:
        assert status != 403, f"{role} should pass {action} ({path})"
    else:
        assert status == 403, f"{role} should be refused {action} ({path}), got {status}"


def test_safety_rules_run_only_for_the_system_link(client):
    for staff in STAFF.values():
        assert client.post("/api/alerts/evaluate", headers=user(staff)).status_code == 403
    assert client.post("/api/alerts/evaluate", headers=SYSTEM_LINK).status_code == 200


def test_meta_lists_each_roles_actions(client):
    for role, staff in STAFF.items():
        allowed = set(client.get("/api/meta", headers=user(staff)).json()["allowed_actions"])
        assert allowed == {action for action, roles in EXPECTED.items() if role in roles}


# ------------------------------------------------------------------ drafts by type


def _insert_draft(feature: str, content: dict) -> str:
    draft_id = f"drf_perm_{feature}_{content.get('role', 'x')}"
    with SessionLocal() as db:
        db.merge(Draft(
            id=draft_id, feature=feature, patient_id="pat_ravi", encounter_id="enc_ipd_1", status="draft_ready",
            content=content, schema_version="v1", prompt_version="v1", model="test",
            created_at=utcnow(), updated_at=utcnow(),
        ))
        db.commit()
    return draft_id


def _steps(client, draft_id: str, staff: str) -> set[str] | None:
    response = client.get(f"/api/drafts/{draft_id}", headers=user(staff))
    if response.status_code == 404:
        return None  # not even readable (billing drafts for anyone but the Admin)
    assert response.status_code == 200, response.text
    return set(response.json()["allowed_steps"])


@pytest.mark.parametrize(
    ("feature", "content", "expected"),
    [
        # Clinical note: doctors edit, only the senior approves or rejects; Admin and nurse do nothing.
        ("F2", {}, {A: set(), S: {"edit", "approve", "reject"}, J: {"edit"}, N: set()}),
        # Discharge: signing needs sign_discharge (senior); junior drafts and edits.
        ("F9", {}, {A: set(), S: {"edit", "approve", "reject"}, J: {"edit"}, N: set()}),
        # Billing drafts are Admin's only: the clinical roles cannot even read them (404, like an unknown id).
        ("F12", {}, {A: {"edit", "approve", "reject"}, S: None, J: None, N: None}),
        ("F13", {}, {A: {"edit", "approve", "reject"}, S: None, J: None, N: None}),
        # A referral: only who may refer (senior), as on the referral form's own routes.
        ("F11", {"format": "referral_v2"}, {A: set(), S: {"edit", "approve", "reject"}, J: set(), N: set()}),
        # A doctor's progress row: the junior writes it, the senior approves it.
        ("F4", {"format": "progress_v2", "role": "doctor"}, {A: set(), S: {"edit", "approve", "reject"}, J: {"edit"}, N: set()}),
        # The nurse table: the nurse writes and signs it; the senior keeps clinical approval rights.
        ("F4", {"format": "progress_v2", "role": "nurse"}, {A: set(), S: {"edit", "approve", "reject"}, J: {"edit"}, N: {"edit", "approve", "reject"}}),
    ],
)
def test_draft_steps_follow_the_draft_type(client, feature, content, expected):
    draft_id = _insert_draft(feature, content)
    for role, steps in expected.items():
        assert _steps(client, draft_id, STAFF[role]) == steps, role


def test_approving_is_refused_by_type_on_the_server(client):
    clinical = _insert_draft("F2", {})
    discharge = _insert_draft("F9", {})
    billing = _insert_draft("F12", {})
    # A billing draft answers clinicians like an unknown id (404), as it does when read.
    for draft_id, refused, status in ((clinical, (ADMIN, JUNIOR, NURSE), 403), (discharge, (ADMIN, JUNIOR, NURSE), 403),
                                      (billing, (SENIOR, JUNIOR, NURSE), 404)):
        for staff in refused:
            assert client.post(f"/api/drafts/{draft_id}/approve", json={}, headers=user(staff)).status_code == status
            assert client.post(f"/api/drafts/{draft_id}/reject", json={"reason": "Not this one, wrong patient"}, headers=user(staff)).status_code == status
    assert client.patch(f"/api/drafts/{clinical}", json={"content": {}}, headers=user(ADMIN)).status_code == 403
    assert client.patch(f"/api/drafts/{billing}", json={"content": {}}, headers=user(SENIOR)).status_code == 404
    assert client.post(f"/api/drafts/{billing}/revise", headers=user(SENIOR)).status_code == 404


def test_billing_drafts_are_not_in_the_seniors_draft_count(client):
    def count(staff):
        return client.get("/api/hospital/dashboard", headers=user(staff)).json()["summary"]["pending_drafts"]

    before = count(SENIOR), count(ADMIN)
    _insert_draft("F12", {})
    assert (count(SENIOR), count(ADMIN)) == (before[0], before[1] + 1)


def test_a_generated_admission_note_is_signed_by_the_senior_not_the_admin(client):
    draft = generate_note(client, "F2", "Patient: chest pain since morning.\nDoctor: admit for observation.")
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(ADMIN)).status_code == 403
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(JUNIOR)).status_code == 403
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(SENIOR)).status_code != 403


# ------------------------------------------------------------------ alerts


def test_critical_alerts_are_acknowledged_by_the_senior_only(client):
    alerts = client.get("/api/alerts").json()["alerts"]
    critical = next(a for a in alerts if a["status"] == "open" and a["severity"] == "critical")
    for staff in (JUNIOR, NURSE, ADMIN):
        assert client.post(f"/api/alerts/{critical['id']}/acknowledge", headers=user(staff)).status_code == 403
    assert client.post(f"/api/alerts/{critical['id']}/acknowledge", headers=user(SENIOR)).status_code == 200


def test_non_critical_alerts_can_be_acknowledged_by_the_nurse(client):
    alerts = client.get("/api/alerts").json()["alerts"]
    other = next(a for a in alerts if a["status"] == "open" and a["severity"] != "critical")
    assert client.post(f"/api/alerts/{other['id']}/acknowledge", headers=user(ADMIN)).status_code == 403
    assert client.post(f"/api/alerts/{other['id']}/acknowledge", headers=user(NURSE)).status_code == 200


# ------------------------------------------------------------------ tasks


NAMES = {S: "Dr. Arjun Rao", J: "Dr. Kiran Patel", N: "Nurse Anita Rao"}


def _insert_task(task_id: str, status: str, role: str) -> str:
    with SessionLocal() as db:
        db.merge(Task(
            id=task_id, patient_id="pat_ravi", encounter_id="enc_ipd_1", title=f"Task for {role}", detail="",
            status=status, priority="routine", due_at=utcnow(), owner=NAMES[role], assigned_to=NAMES[role], assignee_role=role,
            created_by="test", escalation_level=0,
        ))
        db.commit()
    return task_id


def test_only_the_task_manager_accepts_a_proposed_task(client):
    task_id = _insert_task("tsk_perm_proposed", "proposed", N)
    for staff in (NURSE, JUNIOR, ADMIN):
        assert client.patch(f"/api/tasks/{task_id}", json={"status": "accepted"}, headers=user(staff)).status_code == 403
    response = client.patch(f"/api/tasks/{task_id}", json={"status": "accepted"}, headers=user(SENIOR))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"


def test_the_senior_sees_every_task_but_works_only_their_own(client):
    nurse_task = _insert_task("tsk_perm_nurse", "accepted", N)
    senior_ids = {t["id"] for t in client.get("/api/tasks", headers=user(SENIOR)).json()["tasks"]}
    junior_ids = {t["id"] for t in client.get("/api/tasks", headers=user(JUNIOR)).json()["tasks"]}
    assert nurse_task in senior_ids and nurse_task not in junior_ids
    assert client.post(f"/api/tasks/{nurse_task}/acknowledge", headers=user(SENIOR)).status_code == 403
    assert client.post(f"/api/tasks/{nurse_task}/acknowledge", headers=user(NURSE)).status_code == 200


# ------------------------------------------------------------------ hospital pages


def test_dashboard_is_for_admin_and_senior_but_every_role_lists_patients(client):
    for staff, allowed in ((ADMIN, True), (SENIOR, True), (JUNIOR, False), (NURSE, False)):
        assert (client.get("/api/hospital/dashboard", headers=user(staff)).status_code == 200) is allowed
        patients = client.get("/api/hospital/patients", headers=user(staff))
        assert patients.status_code == 200 and patients.json()["patients"]


def test_the_per_patient_dashboard_is_for_admin_and_senior(client):
    for staff, allowed in ((ADMIN, True), (SENIOR, True), (JUNIOR, False), (NURSE, False)):
        status = client.get("/api/dashboard?encounter_id=enc_ipd_1", headers=user(staff)).status_code
        assert (status == 200) is allowed, (staff, status)


def test_the_patient_list_carries_only_the_list_fields(client):
    rows = client.get("/api/hospital/patients", headers=user(NURSE)).json()["patients"]
    assert rows and all(set(row) == {
        "patient_id", "name", "mrn", "age", "sex", "kind", "ward", "bed", "encounter_status",
        "open_alerts", "critical_alerts", "overdue_tasks", "flags", "browsable",
    } for row in rows)
    # No billing or queue counts reach the clinical roles through the list.
    assert not any("claim_gaps" in row or "pending_drafts" in row for row in rows)
    assert 400 <= client.get("/api/hospital/patients", headers={"X-User-Id": "u_nobody"}).status_code < 500


def test_admin_home_is_the_dashboard(client):
    me = client.get("/api/meta", headers=user(ADMIN)).json()["user"]
    assert me["home"] == "/dashboard"


def test_registration_audio_intake_is_admin_only(client):
    """Recording at registration needs register_patient (Admin); clinical roles record on the chart."""
    files = {"file": ("visit.webm", b"\x1aE\xdf\xa3audio", "audio/webm")}
    for staff in (SENIOR, JUNIOR, NURSE):
        assert client.post("/api/intake/audio", files=files, data={"consent": "true"}, headers=user(staff)).status_code == 403


# ------------------------------------------------------------------ discharge sign-off screen

FRONTEND = __import__("pathlib").Path(__file__).resolve().parents[2] / "frontend" / "src"


def test_the_discharge_page_shows_the_sign_panel_to_the_senior_only(client):
    """The routed Discharge page includes the sign-off screen; SignPanel renders nothing without
    sign_discharge, and the server agrees on who holds it."""
    page = (FRONTEND / "pages" / "Discharge.tsx").read_text(encoding="utf-8")
    routed = page.split("export function DischargePage()", 1)[1].split("\n}\n", 1)[0]
    assert "<DischargeDraftPage />" in routed and "<SignPanel" in page
    panel = (FRONTEND / "features" / "f09" / "SignPanel.tsx").read_text(encoding="utf-8")
    assert 'const canApprove = useCan("sign_discharge");' in panel
    assert 'if (!canApprove || draft.status === "approved"' in panel
    for staff, signs in ((SENIOR, True), (JUNIOR, False), (NURSE, False), (ADMIN, False)):
        allowed = client.get("/api/meta", headers=user(staff)).json()["allowed_actions"]
        assert ("sign_discharge" in allowed) is signs, staff
