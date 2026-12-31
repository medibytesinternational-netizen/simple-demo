"""AUD-07: billing and audit data follow the permission table.

revenue_work (billing) and view_audit (audit entries) belong to the Admin alone. The three billing GET routes had
no check, and the dashboards sent recent audit entries (which can hold before/after note text) to the Senior.
"""

from __future__ import annotations

import pytest

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

BILLING_READS = ["/api/revenue/claim-prep", "/api/revenue/claim-prep/pack.html", "/api/revenue/leakage"]
DASHBOARDS = ["/api/dashboard", "/api/hospital/dashboard"]


@pytest.mark.parametrize("path", BILLING_READS)
def test_the_admin_reads_billing(client, path):
    assert client.get(path, headers=user(ADMIN)).status_code == 200


@pytest.mark.parametrize("who", [SENIOR, JUNIOR, NURSE])
@pytest.mark.parametrize("path", BILLING_READS)
def test_nobody_else_reads_billing(client, path, who):
    response = client.get(path, headers=user(who))
    assert response.status_code == 403, response.text
    assert "may not revenue work" in response.json()["detail"]


def test_billing_stays_closed_to_someone_not_signed_in(client):
    for path in BILLING_READS:
        assert client.get(path, headers={"X-User-Id": ""}).status_code in (401, 403)


@pytest.mark.parametrize("path", DASHBOARDS)
def test_the_admin_dashboard_still_lists_recent_audit(client, path):
    body = client.get(path, headers=user(ADMIN)).json()
    assert body["recent_audit"], "the Admin's dashboard shows the latest audit entries"


@pytest.mark.parametrize("path", DASHBOARDS)
def test_the_seniors_dashboard_carries_no_audit_entries(client, path):
    response = client.get(path, headers=user(SENIOR))
    assert response.status_code == 200  # the Senior keeps the dashboard (view_dashboard)
    assert response.json()["recent_audit"] == []


@pytest.mark.parametrize("path", DASHBOARDS)
def test_the_senior_gets_the_dashboard_without_billing_and_nothing_else_changes(client, path):
    admin = client.get(path, headers=user(ADMIN)).json()
    senior = client.get(path, headers=user(SENIOR)).json()
    assert admin["claim"]["total_amount"] and "revenue_at_risk" in admin["illustrative"]  # the Admin keeps billing
    for body in (admin, senior):
        body.pop("recent_audit")
        body.get("hospital", {}).pop("as_of", None)  # the time of the request
    admin.pop("claim")
    del admin["illustrative"]["revenue_at_risk"], admin["illustrative"]["leakage_identified"]
    for part in (admin.get("summary"), admin.get("operational"), *admin.get("patients", [])):
        if part:
            del part["claim_gaps"]
    assert senior == admin


BILL = "evt_seed_billing"  # its title, text and payload carry the amounts


@pytest.mark.parametrize("who", [SENIOR, JUNIOR, NURSE])
def test_the_bill_is_not_on_a_clinicians_timeline(client, who):
    for query in ("", "?types=billing", "?source=billing"):
        body = client.get(f"/api/patients/pat_ravi/timeline{query}", headers=user(who)).json()
        assert not {"billing", "claim_review", "revenue_review"} & ({e["type"] for e in body["events"]} | set(body["facets"]["types"]))
        assert "13,900" not in str(body)
    assert client.get(f"/api/events/{BILL}", headers=user(who)).status_code == 404


def test_the_admin_still_opens_the_bill_from_the_timeline(client):
    body = client.get("/api/patients/pat_ravi/timeline?types=billing", headers=user(ADMIN)).json()
    assert BILL in {e["id"] for e in body["events"]}
    assert client.get(f"/api/events/{BILL}", headers=user(ADMIN)).status_code == 200


def test_latest_notes_carry_billing_drafts_for_the_admin_only(client):
    made = client.post("/api/revenue/claim-prep/explain", headers=user(ADMIN))
    assert made.status_code == 200, made.text
    for who in (SENIOR, JUNIOR, NURSE):
        assert client.get("/api/notes/latest?feature=F12", headers=user(who)).json()["drafts"] == [], who
        assert "F12" not in {d["feature"] for d in client.get("/api/notes/latest", headers=user(who)).json()["drafts"]}, who
    assert client.get("/api/notes/latest?feature=F12", headers=user(ADMIN)).json()["drafts"]


def test_a_clinical_draft_is_not_given_the_bill(client):
    from app.db import SessionLocal
    from app.services.context import build_context
    from app.services.timeline import get_encounter, get_patient, get_state

    with SessionLocal() as db:
        patient = get_patient(db, "pat_ravi")
        encounter = get_encounter(db, patient=patient)
        state = get_state(db, patient, encounter)
        given = {f: {e["id"] for e in build_context(db, patient, encounter, state, f)["evidence_events"]} for f in ("F9", "F12")}
    assert BILL not in given["F9"] and BILL in given["F12"]


def test_the_senior_keeps_the_rest_of_the_dashboard(client):
    """Everything but the audit entries and, since authorization Phase 2 (AZ-07), the billing figures."""
    admin = client.get("/api/dashboard", headers=user(ADMIN)).json()
    senior = client.get("/api/dashboard", headers=user(SENIOR)).json()
    admin.pop("claim")
    admin["operational"].pop("claim_gaps")
    for figure in ("revenue_at_risk", "leakage_identified"):
        admin["illustrative"].pop(figure)
    assert {k: v for k, v in senior.items() if k != "recent_audit"} == {k: v for k, v in admin.items() if k != "recent_audit"}
