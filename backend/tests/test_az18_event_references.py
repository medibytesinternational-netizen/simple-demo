"""Authorization AZ-18: a draft references only its own patient's events.

Browser writes (generic draft edit, referral-form edit, allergy verification) are refused with one answer,
"Referenced event not found", whether the id is unknown or another patient's, and the refusal is logged as
other_patient_record. Generated drafts quietly leave such ids out.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

import pytest

from app.db import SessionLocal
from app.models import Draft, Encounter, Patient
from app.services import identity, security_events
from app.services.drafts import create_draft

from .helpers import ADMIN, SENIOR, inject_event, user
from .test_referral_form import _dictate

WHEN = datetime(2026, 10, 20, 9, 0)
MISSING = "Referenced event not found"


@pytest.fixture()
def denied():
    security_events.reset()
    grabbed = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(json.loads(record.getMessage()))

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [(e["rule"], e["status"]) for e in grabbed if e["event"] == security_events.ACCESS_DENIED]
    security_events.log.removeHandler(handler)
    security_events.reset()


@pytest.fixture()
def events(client):
    """One event of the open patient (Ravi) and one of a second registered patient."""
    made = client.post("/api/patients", headers=user(ADMIN),
                       json={"name": "Priya Nair", "age": 34, "sex": "Female", "allergies": ["Penicillin - rash"]})
    assert made.status_code == 200, made.text
    other = inject_event(patient_id=made.json()["patient"]["id"], encounter_id=made.json()["encounter"]["id"],
                         type="vitals", title="Priya's vitals", occurred_at=WHEN, source="human")
    own = inject_event(type="vitals", title="Ravi's vitals", occurred_at=WHEN, source="human")
    return own, other


def _content(client, draft_id):
    return client.get(f"/api/drafts/{draft_id}").json()["content"]


@pytest.mark.parametrize("route", ["/api/drafts/{id}", "/api/referrals/form/{id}"])
def test_an_edit_naming_another_patients_or_an_unknown_event_is_refused_alike(client, monkeypatch, events, denied, route):
    own, other = events
    draft = _dictate(client, monkeypatch)  # an F11 referral form of Ravi's; the Senior holds refer
    before = _content(client, draft["id"])
    answers = []
    for bad in (other, "evt_no_such_event"):
        security_events.reset()  # repeats within a minute are folded into one entry (Phase 1); count each here
        response = client.patch(route.format(id=draft["id"]), json={"content": {**before, "source_event_ids": [own, bad]}})
        answers.append((response.status_code, response.json()["detail"]))
    assert answers == [(400, MISSING), (400, MISSING)]  # the same answer: nothing tells whether the event exists
    assert other not in json.dumps(answers)
    assert denied() == [("other_patient_record", 400)] * 2
    assert _content(client, draft["id"]) == before  # nothing was saved


@pytest.mark.parametrize("route", ["/api/drafts/{id}", "/api/referrals/form/{id}"])
def test_an_edit_naming_the_patients_own_event_is_kept(client, monkeypatch, events, route):
    own, _ = events
    draft = _dictate(client, monkeypatch)
    content = {**_content(client, draft["id"]), "source_event_ids": [own]}
    response = client.patch(route.format(id=draft["id"]), json={"content": content})
    assert response.status_code == 200, response.text
    saved = client.get(f"/api/drafts/{draft['id']}").json()
    assert saved["content"]["source_event_ids"] == [own] and own in saved["evidence_event_ids"]


def _allergy_draft() -> str:
    with SessionLocal() as db:
        db.add(Draft(id="drf_az18_f2", feature="F2", patient_id="pat_ravi", encounter_id="enc_ipd_1", status="draft_ready",
                     content={"allergies_to_verify": [{"substance": "Penicillin", "verified": False}]},
                     evidence_event_ids=[], created_from_event_ids=[]))
        db.commit()
    return "drf_az18_f2"


def test_allergy_verification_refuses_a_foreign_source_and_keeps_an_own_one(client, events, denied):
    own, other = events
    draft_id = _allergy_draft()
    url = f"/api/drafts/{draft_id}/verify-allergy"
    for bad in (other, "evt_no_such_event"):
        security_events.reset()  # repeats within a minute are folded into one entry (Phase 1); count each here
        refused = client.post(url, json={"substance": "Penicillin", "source_event_id": bad})
        assert (refused.status_code, refused.json()["detail"]) == (400, MISSING)
    assert denied() == [("other_patient_record", 400)] * 2
    assert _content(client, draft_id)["allergies_to_verify"][0]["verified"] is False  # nothing was saved
    kept = client.post(url, json={"substance": "Penicillin", "source_event_id": own})
    assert kept.status_code == 200, kept.text
    assert kept.json()["content"]["allergies_to_verify"][0]["source_event_id"] == own


def test_a_generated_draft_leaves_out_unknown_and_foreign_events(client, events):
    own, other = events
    tokens = identity.set_context(SENIOR, "pat_ravi")
    try:
        with SessionLocal() as db:
            draft = create_draft(
                db, feature="F11", patient=db.get(Patient, "pat_ravi"), encounter=db.get(Encounter, "enc_ipd_1"),
                content={"specialty": "Cardiology", "source_event_ids": [own, other, "evt_no_such_event", "seg_1"],
                         "question": {"text": "Rate control?", "source_event_ids": [other], "source_segment_ids": []},
                         "relevant_results": [{"text": "Troponin", "source_event_id": other}]},
            )
            db.commit()
            assert draft.content["source_event_ids"] == [own, "seg_1"]  # non-event references are not touched
            assert draft.content["question"]["source_event_ids"] == []
            assert draft.content["relevant_results"][0]["source_event_id"] == ""
            assert draft.evidence_event_ids == [own]
    finally:
        identity.reset_context(tokens)


def _f3_draft(draft_id: str) -> str:
    with SessionLocal() as db:
        db.add(Draft(id=draft_id, feature="F3", patient_id="pat_ravi", encounter_id="enc_ipd_1", status="draft_ready",
                     content={"summary": "x"}, evidence_event_ids=[], created_from_event_ids=[]))
        db.commit()
    return draft_id


def test_approving_with_content_naming_another_patients_or_an_unknown_event_is_refused_alike(client, events, denied):
    """Content sent with the approval is a browser write too: it used to sign another patient's event id."""
    _, other = events
    answers = []
    for n, bad in enumerate((other, "evt_no_such_event")):
        security_events.reset()
        draft_id = _f3_draft(f"drf_az18_approve_{n}")
        response = client.post(f"/api/drafts/{draft_id}/approve",
                               json={"content": {"note_claims": [{"text": "claim", "source_event_ids": [bad]}]}})
        answers.append((response.status_code, response.json()["detail"]))
        with SessionLocal() as db:
            assert db.get(Draft, draft_id).status == "draft_ready"  # not signed
    assert answers == [(400, MISSING), (400, MISSING)]
    assert other not in json.dumps(answers)
    assert denied() == [("other_patient_record", 400)] * 2


def test_approving_with_the_patients_own_event_signs_and_audits_what_was_signed(client, events):
    own, _ = events
    draft_id = _f3_draft("drf_az18_approve_own")
    response = client.post(f"/api/drafts/{draft_id}/approve",
                           json={"content": {"note_claims": [{"text": "claim", "source_event_ids": [own]}]}})
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        draft = db.get(Draft, draft_id)
        assert draft.status == "approved" and list(draft.evidence_event_ids) == [own]
