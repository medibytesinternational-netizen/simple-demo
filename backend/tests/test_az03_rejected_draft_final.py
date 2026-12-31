"""Authorization AZ-03 and AZ-13 (Phase 4, Step 1): a rejected draft is final, and edit and reject are race-safe.

A rejected draft can no longer be edited (generic edit, referral form, allergy verification) or rejected again: 409
(decision D-AZ-P4-2), recorded as a draft_step refusal, with no normal audit entry and nothing changed. Corrections
go through a newly generated draft. Approved drafts keep their 400. Edit and reject now take the draft's row lock,
as approval does, so a simultaneous approve and reject leave one consistent state.
"""

from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditEntry, Draft
from app.services import security_events
from app.services.drafts import REJECTED_IS_FINAL

from .helpers import SENIOR, FakeMediBytesHTTP, inject_event, user
from .test_aud09_concurrent_requests import audit_entries, gate, race, timeline
from .test_progress_notes import _draft
from .test_referral_form import _dictate

DOCTOR = user(SENIOR)
REASON = {"reason": "Wrong patient context for this note"}


@pytest.fixture()
def denied():
    security_events.reset()
    grabbed = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(json.loads(record.getMessage()))

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [(e["rule"], e["action"], e["status"]) for e in grabbed if e["event"] == security_events.ACCESS_DENIED]
    security_events.log.removeHandler(handler)
    security_events.reset()


def _snapshot(draft_id: str) -> tuple:
    with SessionLocal() as db:
        draft = db.get(Draft, draft_id)
        audits = db.scalar(select(AuditEntry.id).where(AuditEntry.entity_id == draft_id).order_by(AuditEntry.id.desc()).limit(1))
        return draft.status, draft.content, draft.rejected_reason, draft.edited_by, audits


def _rejected_referral_form(client, monkeypatch) -> dict:
    draft = _dictate(client, monkeypatch)  # an F11 referral form of Ravi's; the Senior holds refer
    assert client.post(f"/api/drafts/{draft['id']}/reject", json=REASON, headers=DOCTOR).status_code == 200
    return draft


@pytest.mark.parametrize("route", ["/api/drafts/{id}", "/api/referrals/form/{id}"])
def test_editing_a_rejected_draft_is_refused_with_409_and_changes_nothing(client, monkeypatch, denied, route):
    draft = _rejected_referral_form(client, monkeypatch)
    before = _snapshot(draft["id"])
    content = {**client.get(f"/api/drafts/{draft['id']}").json()["content"], "reason": "Edited after rejection"}
    security_events.reset()
    refused = client.patch(route.format(id=draft["id"]), json={"content": content}, headers=DOCTOR)
    assert (refused.status_code, refused.json()["detail"]) == (409, REJECTED_IS_FINAL)
    assert denied() == [("draft_step", "edit", 409)]
    assert _snapshot(draft["id"]) == before  # same status, content and latest audit entry: no draft_edited
    # And it still cannot be signed (the AZ-03 reproduction: reject, edit, approve).
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=DOCTOR).status_code == 400


@pytest.mark.parametrize("route", ["/api/drafts/{id}/reject", "/api/referrals/form/{id}/discard"])
def test_a_rejected_draft_cannot_be_rejected_again(client, monkeypatch, denied, route):
    draft = _rejected_referral_form(client, monkeypatch)
    before = _snapshot(draft["id"])
    security_events.reset()
    refused = client.post(route.format(id=draft["id"]), json={"reason": "A second, different rejection reason"},
                          headers=DOCTOR)
    assert (refused.status_code, refused.json()["detail"]) == (409, REJECTED_IS_FINAL)
    assert denied() == [("draft_step", "reject", 409)]
    assert _snapshot(draft["id"]) == before  # the first reason stands; no second draft_rejected entry
    assert len(audit_entries(draft["id"], "draft_rejected")) == 1


def _closed_state(status: str) -> dict:
    """What the clinical schema requires of a closed draft: a reason, or the signed event (0001_core.sql)."""
    if status == "rejected":
        return {"rejected_reason": REASON["reason"]}
    return {"committed_event_id": inject_event(type="note", title="Signed admission assessment", source="human")}


def _allergy_draft(status: str) -> str:
    draft_id = f"drf_az03_f2_{status}"
    with SessionLocal() as db:
        db.add(Draft(id=draft_id, feature="F2", patient_id="pat_ravi", encounter_id="enc_ipd_1", status=status,
                     content={"allergies_to_verify": [{"substance": "Penicillin", "verified": False}]},
                     evidence_event_ids=[], created_from_event_ids=[], **_closed_state(status)))
        db.commit()
    return draft_id


def test_allergy_verification_on_a_rejected_draft_is_409_and_on_an_approved_one_stays_400(client, denied):
    rejected, approved = _allergy_draft("rejected"), _allergy_draft("approved")
    body = {"substance": "Penicillin"}
    security_events.reset()
    refused = client.post(f"/api/drafts/{rejected}/verify-allergy", json=body, headers=DOCTOR)
    assert (refused.status_code, refused.json()["detail"]) == (409, REJECTED_IS_FINAL)
    assert denied() == [("draft_step", "verify_allergy", 409)]
    still = client.post(f"/api/drafts/{approved}/verify-allergy", json=body, headers=DOCTOR)
    assert (still.status_code, still.json()["detail"]) == (400, "This draft is no longer open for verification")
    for draft_id in (rejected, approved):
        assert client.get(f"/api/drafts/{draft_id}").json()["content"]["allergies_to_verify"][0]["verified"] is False


def test_approved_drafts_keep_their_400(client, monkeypatch):
    draft = _dictate(client, monkeypatch)
    content = client.get(f"/api/drafts/{draft['id']}").json()["content"]
    with SessionLocal() as db:
        row = db.get(Draft, draft["id"])  # the state only; signing is not what is tested here
        row.status, row.committed_event_id = "approved", _closed_state("approved")["committed_event_id"]
        db.commit()
    edit = client.patch(f"/api/drafts/{draft['id']}", json={"content": content}, headers=DOCTOR)
    assert (edit.status_code, edit.json()["detail"]) == (400, "Approved drafts cannot be edited")
    reject = client.post(f"/api/drafts/{draft['id']}/reject", json=REASON, headers=DOCTOR)
    assert (reject.status_code, reject.json()["detail"]) == (400, "Approved drafts cannot be rejected")


def test_a_simultaneous_approve_and_reject_leave_one_consistent_state(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake)  # an F4 progress draft the Senior may approve and reject
    # Hold both requests after their status checks: without reject's row lock both would pass and both write.
    gate(monkeypatch, "app.services.drafts.acting_name")
    base = f"/api/drafts/{draft['id']}"
    approved, rejected = race(lambda: client.post(f"{base}/approve", json={}, headers=DOCTOR),
                              lambda: client.post(f"{base}/reject", json=REASON, headers=DOCTOR))
    codes = sorted([approved.status_code, rejected.status_code])
    assert codes[0] == 200 and codes[1] in (400, 409), (approved.text[:200], rejected.text[:200])
    signed = timeline(client, draft_id=draft["id"])
    with SessionLocal() as db:
        status = db.get(Draft, draft["id"]).status
    if status == "approved":
        assert len(signed) == 1 and not audit_entries(draft["id"], "draft_rejected")
    else:
        assert status == "rejected" and not signed and not audit_entries(draft["id"], "draft_approved")


# --- legacy drafts: rejected, then edited before AZ-03 ---------------------------------------------------------

def _legacy_revived(draft_id: str) -> None:
    """What a draft rejected and then edited before AZ-03 looks like: human_edited, still holding its reason."""
    with SessionLocal() as db:
        row = db.get(Draft, draft_id)
        row.status, row.rejected_reason = "human_edited", REASON["reason"]
        db.commit()


@pytest.mark.parametrize("route", ["/api/drafts/{id}/approve", "/api/referrals/form/{id}/approve"])
def test_a_legacy_revived_draft_cannot_be_approved(client, monkeypatch, denied, route):
    draft = _dictate(client, monkeypatch)
    _legacy_revived(draft["id"])
    before = _snapshot(draft["id"])
    security_events.reset()
    refused = client.post(route.format(id=draft["id"]), json={}, headers=DOCTOR)
    assert (refused.status_code, refused.json()["detail"]) == (409, REJECTED_IS_FINAL)
    assert denied() == [("draft_step", "approve", 409)]
    assert _snapshot(draft["id"]) == before  # status, content, reason and latest audit entry unchanged
    assert not audit_entries(draft["id"], "draft_approved") and not timeline(client, draft_id=draft["id"])


def test_a_draft_never_rejected_is_still_approved(client, monkeypatch, denied):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake)  # an F4 progress draft, never rejected
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=DOCTOR)
    assert approved.status_code == 200, approved.text
    assert approved.json()["draft"]["status"] == "approved" and len(timeline(client, draft_id=draft["id"])) == 1
    assert denied() == []
