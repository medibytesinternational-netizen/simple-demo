"""Authorization roadmap Phase 2: billing and infrastructure data reach only the roles that hold them.

AZ-07 the dashboards' billing blocks, AZ-08 billing drafts and their timeline events, AZ-19 the integration host. The
server removes the data itself: hiding a tile in the browser is never the control. Every role is checked.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.services import identity, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

CLINICAL = (SENIOR, JUNIOR, NURSE)
EVERYONE = (ADMIN, *CLINICAL)


@pytest.fixture()
def denied():
    security_events.reset()
    grabbed = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(json.loads(record.getMessage()))

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [e for e in grabbed if e["event"] == security_events.ACCESS_DENIED]
    security_events.log.removeHandler(handler)
    security_events.reset()


def _billing_draft(client) -> dict:
    """An F12 claim draft (the Admin's billing work), approved so it is also on the timeline."""
    explained = client.post("/api/revenue/claim-prep/explain", headers=user(ADMIN))
    assert explained.status_code == 200, explained.text
    draft = explained.json()["draft"]
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(ADMIN))
    assert approved.status_code == 200, approved.text
    return approved.json()["event"]


# ------------------------------------------------------------------ AZ-07 dashboards


def test_the_encounter_dashboard_shows_billing_to_the_admin_only(client):
    admin = client.get("/api/dashboard", headers=user(ADMIN)).json()
    assert {"claim", "illustrative"} <= set(admin)
    assert {"revenue_at_risk", "leakage_identified"} <= set(admin["illustrative"])
    assert "claim_gaps" in admin["operational"]

    senior = client.get("/api/dashboard", headers=user(SENIOR))
    assert senior.status_code == 200
    body = senior.json()
    assert "claim" not in body and "claim_gaps" not in body["operational"]
    assert set(body["illustrative"]) == {"clinician_minutes_saved", "note"}
    assert body["operational"]["open_alerts"] == admin["operational"]["open_alerts"]  # clinical counts unchanged
    assert "amount" not in json.dumps(body)

    for staff in (JUNIOR, NURSE):  # view_dashboard: Admin and Senior, unchanged
        assert client.get("/api/dashboard", headers=user(staff)).status_code == 403


def test_the_hospital_dashboard_shows_billing_to_the_admin_only(client):
    admin = client.get("/api/hospital/dashboard", headers=user(ADMIN)).json()
    assert "claim" in admin and "claim_gaps" in admin["summary"]
    assert all("claim_gaps" in row for row in admin["patients"])

    body = client.get("/api/hospital/dashboard", headers=user(SENIOR)).json()
    assert "claim" not in body and "claim_gaps" not in body["summary"]
    assert not any("claim_gaps" in row for row in body["patients"])
    assert set(body["illustrative"]) == {"clinician_minutes_saved", "note"}
    assert body["summary"]["critical_alerts"] == admin["summary"]["critical_alerts"]
    assert [row["patient_id"] for row in body["patients"]] == [row["patient_id"] for row in admin["patients"]]

    for staff in (JUNIOR, NURSE):
        assert client.get("/api/hospital/dashboard", headers=user(staff)).status_code == 403


# ------------------------------------------------------------------ AZ-08 billing drafts and events


def test_latest_notes_never_return_a_billing_draft_to_a_clinical_role(client):
    _billing_draft(client)
    admin = client.get("/api/notes/latest?feature=F12", headers=user(ADMIN)).json()["drafts"]
    assert [d["feature"] for d in admin] == ["F12"]
    for staff in CLINICAL:
        assert client.get("/api/notes/latest?feature=F12", headers=user(staff)).json()["drafts"] == []
        every = client.get("/api/notes/latest", headers=user(staff)).json()["drafts"]
        assert not {d["feature"] for d in every} & {"F12", "F13"}, staff


def test_billing_events_leave_the_timeline_of_clinical_roles(client, denied):
    event = _billing_draft(client)
    assert event["type"] == "claim_review"
    timeline = "/api/patients/pat_ravi/timeline"
    admin = client.get(timeline, headers=user(ADMIN)).json()
    assert event["id"] in {e["id"] for e in admin["events"]} and "claim_review" in admin["facets"]["types"]
    assert client.get(f"/api/events/{event['id']}", headers=user(ADMIN)).status_code == 200

    for staff in CLINICAL:
        body = client.get(timeline, headers=user(staff)).json()
        assert not {e["type"] for e in body["events"]} & {"claim_review", "revenue_review"}, staff
        assert not {"claim_review", "revenue_review"} & set(body["facets"]["types"])
        asked = client.get(f"{timeline}?types=claim_review", headers=user(staff)).json()
        assert asked["events"] == []
        detail = client.get(f"/api/events/{event['id']}", headers=user(staff))
        assert detail.status_code == 404 and detail.json()["detail"] == "Event not found"
        assert len(body["events"]) > 0  # the clinical record itself is still there
    refusals = [e for e in denied() if e["route"] == "/api/events/{event_id}"]
    assert [(e["account"], e["action"], e["status"]) for e in refusals] == [(s, "revenue_work", 404) for s in CLINICAL]


def test_a_billing_draft_by_id_is_refused_and_recorded(client, denied):
    explained = client.post("/api/revenue/claim-prep/explain", headers=user(ADMIN)).json()["draft"]
    assert client.get(f"/api/drafts/{explained['id']}", headers=user(ADMIN)).status_code == 200
    response = client.get(f"/api/drafts/{explained['id']}", headers=user(NURSE))
    assert response.status_code == 404 and response.json()["detail"] == "Draft not found"
    [entry] = denied()
    assert (entry["account"], entry["rule"], entry["action"], entry["route"]) == (
        NURSE, "role", "revenue_work", "/api/drafts/{draft_id}")


# ------------------------------------------------------------------ AZ-19 integration status


# ------------------------------------------------------------------ D-AZ-12 decisions (approved 2026-12-29)


@pytest.mark.parametrize("path, action", [("/api/integrations/status", "view_insights"), ("/api/users", "manage_accounts")])
def test_integration_status_and_the_staff_list_are_admin_only(client, denied, path, action):
    admin = client.get(path, headers=user(ADMIN))
    assert admin.status_code == 200, admin.text
    if path == "/api/users":
        assert {u["role"] for u in admin.json()["users"]} >= {"doctor", "senior_doctor", "junior_doctor", "nurse"}
    else:
        assert "host" in admin.json()
    for staff in CLINICAL:
        refused = client.get(path, headers=user(staff))
        assert refused.status_code == 403
        assert "host" not in refused.text and "users" not in refused.json()
    logged = denied()
    assert [(e["role"], e["action"], e["route"]) for e in logged] == [
        (identity.DIRECTORY[staff].role, action, path) for staff in CLINICAL]
    assert client.get(path, headers={"X-User-Id": ""}).status_code == 401


def test_the_admin_no_longer_writes_progress_reports_or_uploads_documents(client, denied):
    upload = {"file": ("report.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png")}
    assert client.post("/api/progress-notes/report", headers=user(ADMIN)).status_code == 403
    assert client.post("/api/documents/upload", files=upload, headers=user(ADMIN)).status_code == 403
    assert [e["action"] for e in denied()] == ["progress_report", "upload_document"]
    assert "upload_document" not in client.get("/api/meta", headers=user(ADMIN)).json()["allowed_actions"]


def test_every_f9_draft_route_asks_for_discharge_draft(client, denied):
    body = {"feature": "F9", "transcript": "Discharge planned for tomorrow, stable."}
    refused = client.post("/api/notes/generate", json=body, headers=user(NURSE))
    assert refused.status_code == 403
    assert "discharge summaries" in refused.json()["detail"]
    assert [(e["rule"], e["action"]) for e in denied()] == [("role", "discharge_draft")]
    assert client.post("/api/discharge/generate", headers=user(NURSE)).status_code == 403


def test_f11_referral_drafts_need_refer_on_both_edit_routes(client, monkeypatch, denied):
    """Clinical lead decision: the Junior no longer edits a referral through the generic draft route."""
    from .test_referral_form import _dictate

    draft = _dictate(client, monkeypatch)  # the Senior dictates the referral
    content = {"content": draft["content"]}
    security_events.reset()
    for staff in (JUNIOR, NURSE, ADMIN):
        assert client.patch(f"/api/drafts/{draft['id']}", json=content, headers=user(staff)).status_code == 403
        assert client.patch(f"/api/referrals/form/{draft['id']}", json=content, headers=user(staff)).status_code == 403
        assert "edit" not in client.get(f"/api/drafts/{draft['id']}", headers=user(staff)).json()["allowed_steps"]
    logged = [(e["role"], e["rule"], e["action"]) for e in denied()]
    for staff in (JUNIOR, NURSE, ADMIN):
        role = identity.DIRECTORY[staff].role
        assert (role, "draft_step", "edit") in logged and (role, "role", "refer") in logged
    # The Senior keeps both routes and every step.
    assert client.patch(f"/api/drafts/{draft['id']}", json=content, headers=user(SENIOR)).status_code == 200
    assert client.patch(f"/api/referrals/form/{draft['id']}", json=content, headers=user(SENIOR)).status_code == 200
    assert client.get(f"/api/drafts/{draft['id']}", headers=user(SENIOR)).json()["allowed_steps"] == ["edit", "approve", "reject"]
    # The Junior's worklist no longer offers a referral it cannot open for editing; the Senior's still does.
    junior_work = client.get("/api/my-work", headers=user(JUNIOR)).json().get("drafts", [])
    senior_work = client.get("/api/my-work", headers=user(SENIOR)).json().get("drafts", [])
    assert draft["id"] not in [d["id"] for d in junior_work]
    assert draft["id"] in [d["id"] for d in senior_work]


def test_only_the_senior_orders_medicine(client, denied):
    """Clinical lead decision: the Junior stays refused (no longer provisional)."""
    assert identity.PERMISSIONS["order_medicine"] == {identity.SENIOR}
    for staff in (ADMIN, JUNIOR, NURSE):
        assert client.post("/api/medications/orders", json={}, headers=user(staff)).status_code == 403
    assert [e["action"] for e in denied()] == ["order_medicine"] * 3
    assert client.post("/api/medications/orders", json={}, headers=user(SENIOR)).status_code == 422  # allowed, body checked


def test_the_progress_report_button_follows_the_permission():
    """The Admin would otherwise see a button the server refuses."""
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "frontend/src/features/f04/ProgressNotes.tsx").read_text(encoding="utf-8")
    assert 'useCan("progress_report")' in source and "{canReport ? (" in source


# ------------------------------------------------------------------ review_care_team stays Admin-only


def test_the_review_care_team_permission_stays_admin_only(client):
    assert identity.PERMISSIONS["review_care_team"] == {identity.ADMIN}
    for staff in EVERYONE:
        expected = 200 if staff == ADMIN else 403
        assert client.get("/api/care-team/review", headers=user(staff)).status_code == expected
