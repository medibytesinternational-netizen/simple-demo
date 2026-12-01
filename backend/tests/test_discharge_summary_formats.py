"""The discharge summary reads the hospital-format notes (OPD, admission, referral) made from voice."""

from __future__ import annotations

from datetime import timedelta

from app.db import SessionLocal, utcnow
from app.models import Encounter, Patient, TimelineEvent
from app.services import discharge_form as dc

from .helpers import inject_event


def _event(kind, payload, body=""):
    return TimelineEvent(type=kind, payload=payload, body_text=body, title="Note")


def test_opd_note_is_labelled_and_complaints_are_not_repeated_as_history():
    event = _event("consult_note", {
        "format": "opd_v2",
        "chief_complaints": [{"text": "Fever for three days."}, {"text": "Cough."}],
        "history_of_present_illness": {"text": "Fever for three days. Cough."},
        "allergies": [{"text": "Penicillin gives a rash."}],
    }, body="Fever for three days. Cough. Fever for three days. Cough.")
    assert dc._note_lines(event) == ["Complaints: Fever for three days.; Cough.", "Allergies: Penicillin gives a rash."]


def test_admission_note_shows_ward_diagnosis_and_treatment():
    event = _event("admission_note", {
        "format": "admit_v2",
        "ward": {"text": "Ward 4"},
        "admission_type": {"text": "Emergency"},
        "provisional_diagnosis": [{"text": "Pneumonia"}],
        "proposed_treatment": [{"text": "IV antibiotics"}],
    })
    assert dc._note_lines(event) == ["Admitted to: Ward 4 (Emergency)", "Diagnosis: Pneumonia", "Treatment: IV antibiotics"]


def test_referral_is_part_of_the_summary():
    assert "referral" in dc.NOTE_TYPES
    event = _event("referral", {
        "format": "referral_v2",
        "department": {"text": "Cardiology"},
        "referral_type": "urgent",
        "unit_chief": {"text": "Dr. Rao"},
        "salient_details": [{"text": "Irregular heartbeat."}],
    })
    assert dc._note_lines(event) == ["Referral to: Cardiology (urgent), Dr. Rao", "Reason: Irregular heartbeat."]


def test_older_note_layouts_print_as_before():
    assert dc._note_lines(_event("round_note", {"note_claims": [{"text": "Afebrile."}]})) == ["Afebrile."]


def test_reason_is_the_admission_diagnosis_and_complaints_come_from_the_doctor(client):
    later = utcnow() + timedelta(days=2)
    inject_event(type="admission_note", title="Admission assessment", status="approved", occurred_at=later,
                 payload={"format": "admit_v2", "provisional_diagnosis": [{"text": "Severe cellulitis"}],
                          "proposed_treatment": [{"text": "IV clindamycin"}]})
    inject_event(type="progress_note", title="Doctor's progress note", status="approved", occurred_at=later + timedelta(hours=1),
                 payload={"format": "progress_v2", "notes": [{"text": "Leg less red."}]})
    inject_event(type="nurse_progress_note", title="Nurse's progress note", status="approved", occurred_at=later + timedelta(hours=2),
                 payload={"format": "progress_v2", "notes": [{"text": "Slept well."}]})
    with SessionLocal() as db:
        patient = db.get(Patient, "pat_ravi")
        encounter = db.get(Encounter, "enc_ipd_1")
        summary = dc.build(db, patient, encounter, {"encounter": {}})["summary"]
    assert summary["reason"] == ["Severe cellulitis"]
    assert summary["current"] == ["Leg less red."]


def test_low_salt_diet_label_ticks_for_hypertensive_and_low_salt():
    labels = [label for label, _words in dc.DIETS]
    assert "Low salt (hypertensive)" in labels
    words = dict(dc.DIETS)["Low salt (hypertensive)"]
    assert "hypertensive" in words and "low salt" in words


def test_frontend_shows_referral_reply_buttons_and_round_notes_in_the_chart():
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    referral = (src / "features" / "f11" / "ReferralForm.tsx").read_text(encoding="utf-8")
    assert "Mark acknowledged" in referral and "Record response" in referral and "/acknowledge" in referral
    chart = (src / "features" / "f16" / "EventBody.tsx").read_text(encoding="utf-8")
    assert 'event.type === "round_note"' in chart and "note_claims" in chart
