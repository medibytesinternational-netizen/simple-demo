"""What a clinician signs is what they were shown: values the signing screen never displays cannot ride along in a
draft and come out in the hospital message or on the discharge report."""

from __future__ import annotations

import pytest

from app.db import SessionLocal, utcnow
from app.models import Draft, TimelineEvent
from app.models_ext.s17_integration import OutboundMessage
from app.services.timeline import add_event

from .helpers import JUNIOR, NURSE, SENIOR, FakeMediBytesHTTP, user
from .test_progress_notes import _draft
from .test_referral_form import _dictate

HIDDEN = "Stop all anticoagulation today"
TAMPERED = {"urgency": "emergency", "specialty": "Psychiatry", "specialist": "Dr. Nobody",
            "question": {"text": HIDDEN, "human_authored": True}, "history": {"text": HIDDEN, "human_authored": True}}


def _complete_referral(client, monkeypatch) -> str:
    draft = _dictate(client, monkeypatch)
    filled = client.patch(f"/api/referrals/form/{draft['id']}", headers=user(SENIOR), json={"content": {
        "unit_chief": {"text": "Dr. Rao", "human_authored": True}}})
    assert filled.status_code == 200, filled.text
    return draft["id"]


def test_only_someone_who_may_refer_edits_a_referral(client, monkeypatch):
    draft_id = _complete_referral(client, monkeypatch)
    content = client.get(f"/api/drafts/{draft_id}", headers=user(SENIOR)).json()["content"]
    refused = client.patch(f"/api/drafts/{draft_id}", json={"content": {**content, **TAMPERED}}, headers=user(JUNIOR))
    assert refused.status_code == 403, refused.text


@pytest.mark.parametrize("route", ["/api/referrals/form/{}/approve", "/api/drafts/{}/approve"])
def test_a_signed_referral_sends_what_the_form_showed(client, monkeypatch, route):
    draft_id = _complete_referral(client, monkeypatch)
    with SessionLocal() as db:  # as left by an edit made before the rule above
        draft = db.get(Draft, draft_id)
        draft.content = {**draft.content, **TAMPERED}
        db.commit()
    signed = client.post(route.format(draft_id), json={}, headers=user(SENIOR))
    assert signed.status_code == 200, signed.text
    with SessionLocal() as db:
        saved = db.get(Draft, draft_id)
        event = db.get(TimelineEvent, saved.committed_event_id)
        sent = db.query(OutboundMessage).filter(OutboundMessage.source_event_id == event.id).one().payload
        for content in (saved.content, event.payload):
            assert (content["urgency"], content["specialty"], content["specialist"]) == ("urgent", "Cardiology", "Dr. Rao")
            assert content["question"] is None and content["history"] is None
        assert HIDDEN not in event.body_text and HIDDEN not in str(sent)
        assert (sent["priority"], sent["code"]["text"], sent["performer"][0]["display"]) == ("urgent", "Cardiology", "Dr. Rao")


def _hidden(content: dict) -> dict:
    claim = {"text": HIDDEN, "human_authored": True}
    return {**content, "plan": claim, "objective": claim, "subjective": claim, "assessment": [claim], "exam": {"general": claim}}


def _report(client) -> str:
    made = client.post("/api/discharge/report", headers=user(SENIOR))
    assert made.status_code == 200, made.text
    return client.get(f"/api/documents/{made.json()['document_id']}/file", headers=user(SENIOR)).text


def test_a_nurse_cannot_put_a_hidden_plan_on_the_discharge_report(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="nurse", headers=user(NURSE), texts=("Slept well",))
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json={"content": _hidden(draft["content"])}, headers=user(NURSE))
    assert signed.status_code == 200, signed.text
    assert HIDDEN not in signed.text
    page = _report(client)
    assert HIDDEN not in page and "Slept well" in page


def test_a_hidden_plan_already_saved_in_a_draft_is_not_signed(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="doctor", headers=user(JUNIOR), texts=("Afebrile",))
    edited = client.patch(f"/api/drafts/{draft['id']}", json={"content": _hidden(draft["content"])}, headers=user(JUNIOR))
    assert edited.status_code == 200 and HIDDEN not in edited.text
    with SessionLocal() as db:  # saved before the rule
        row = db.get(Draft, draft["id"])
        row.content = _hidden(row.content)
        db.commit()
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(SENIOR))
    assert signed.status_code == 200, signed.text
    assert HIDDEN not in signed.text


def test_a_hidden_plan_in_a_note_signed_earlier_does_not_print(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="nurse", headers=user(NURSE), texts=("Slept well",))
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(NURSE))
    assert signed.status_code == 200, signed.text
    note = signed.json()["event"]
    with SessionLocal() as db:  # a second note, as the old code signed it (a signed event itself is write-once)
        add_event(db, patient_id="pat_ravi", encounter_id=note["encounter_id"], type="nurse_progress_note", title=note["title"],
                  payload=_hidden(note["payload"]), source="F4", author_name="Test", approved_by="Test", occurred_at=utcnow())
        db.commit()
    page = _report(client)
    assert HIDDEN not in page and "Slept well" in page
