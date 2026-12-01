from __future__ import annotations

from app.db import SessionLocal
from app.services.report_templates import generate_report_template


def _note(**values):
    return {
        "present_illness": values.get("present_illness", ""),
        "examination_findings": values.get("examination_findings", ""),
        "previous_diagnosis": values.get("previous_diagnosis", ""),
        "plan_of_management": values.get("plan_of_management", ""),
        "diet_instructions": values.get("diet_instructions", ""),
        "general_instructions": values.get("general_instructions", ""),
    }


def _generate(feature, note, warnings=None):
    with SessionLocal() as db:
        content, call = generate_report_template(db, feature, note, warnings or [], "evt-source")
        db.rollback()
    return content, call


def test_opd_template_keeps_only_supported_claims_and_review_warnings():
    warnings = [{"section": "present_illness", "text": "Check the duration."}]
    content, call = _generate("F1", _note(present_illness="Cough for two weeks."), warnings)
    assert content["format"] == "opd_v2"
    assert content["chief_complaints"][0]["text"] == "Cough for two weeks."
    assert content["history_of_present_illness"]["text"] == "Cough for two weeks."
    assert content["mode_of_admission"] is None
    assert "Mode of admission" in content["not_documented"]
    assert content["needs_review"] == warnings
    assert call.mode == "cached"


def test_admission_fields_missing_from_api_stay_empty():
    note = _note(plan_of_management="Start IV ceftriaxone 1 g twice daily. Get a chest x-ray.")
    content, _ = _generate("F2", note)
    assert content["format"] == "admit_v2"
    assert content["admission_type"] is None and content["ward"] is None
    assert content["proposed_treatment"][0]["text"] == "Start IV ceftriaxone 1 g twice daily."
    assert content["imaging_studies"][0]["text"] == "Get a chest x-ray."
    assert "Elective or emergency" in content["not_documented"]
    assert "Admit to ward" in content["not_documented"]


def test_referral_unit_chief_stays_empty_and_review_items_reach_the_form():
    warnings = [{"section": "plan_of_management", "text": "Check the referral urgency."}]
    note = _note(plan_of_management="Urgent referral to Cardiology; please advise on rate control.")
    content, _ = _generate("F11", note, warnings)
    assert content["format"] == "referral_v2"
    assert content["referral_type"] == "urgent"
    assert content["department"]["text"] == "Cardiology"
    assert content["unit_chief"] is None
    assert "Unit chief requested of" in content["not_documented"]
    assert content["needs_review"] == warnings


def test_progress_note_uses_all_six_source_sections_without_rewriting_them():
    note = _note(present_illness="Afebrile today.", examination_findings="Chest clear.", plan_of_management="Review tomorrow.")
    content, _ = _generate("F4", note)
    assert content["format"] == "progress_v2"
    assert [item["text"] for item in content["notes"]] == ["Afebrile today.", "Chest clear.", "Review tomorrow."]
    assert all(item["source_event_ids"] == ["evt-source"] for item in content["notes"])


def test_admission_dictation_fills_diagnosis_treatment_outcome_and_complications():
    """The admission wording used in manual testing: each spoken field lands in its own heading."""
    from app.services.note_structure import transcript_to_note

    text = (
        "Admit to general medicine. Diagnosis is community acquired pneumonia. Proposed treatment: IV antibiotics and fluids. "
        "Expected outcome: recovery in five days. Possible complication: sepsis. He is allergic to penicillin. "
        "Investigations: chest X-ray and complete blood count."
    )
    note, review = transcript_to_note(text)
    content, _ = _generate("F2", note, review)
    assert content["speciality"]["text"] == "general medicine"
    assert [c["text"] for c in content["provisional_diagnosis"]] == ["Diagnosis is community acquired pneumonia."]
    assert [c["text"] for c in content["proposed_treatment"]] == ["Proposed treatment: IV antibiotics and fluids."]
    assert content["expected_outcome"]["text"] == "Expected outcome: recovery in five days."
    assert [c["text"] for c in content["possible_complications"]] == ["Possible complication: sepsis."]
    # One test list is split: the X-ray is imaging and the blood count is a lab, each in the doctor's words.
    assert [c["text"] for c in content["admission_labs"]] == ["complete blood count"]
    assert [c["text"] for c in content["imaging_studies"]] == ["chest X-ray"]
    # Fields the voice cannot supply stay for the clinician.
    assert content["ward"] is None and content["admission_type"] is None and content["cost_category"] is None


def test_a_past_diagnosis_is_not_the_admission_diagnosis():
    note = _note(previous_diagnosis="Previously diagnosed with diabetes.", present_illness="Diagnosis is cellulitis.")
    content, _ = _generate("F2", note)
    assert [c["text"] for c in content["provisional_diagnosis"]] == ["Diagnosis is cellulitis."]


def test_iv_fluids_are_treatment_but_drinking_fluids_is_diet_advice():
    from app.services.note_structure import transcript_to_note

    note, _ = transcript_to_note("Drink plenty of fluids. Start IV fluids.")
    assert note["diet_instructions"] == "Drink plenty of fluids."
    assert note["plan_of_management"] == "Start IV fluids."


def test_identity_sentences_are_not_chief_complaints():
    """Name and age said aloud fill the registration form; they are not complaints."""
    from app.services.note_structure import transcript_to_note

    note, review = transcript_to_note("Patient name is Priya. Age 32 female. She has headache and vomiting for two days.")
    content, _ = _generate("F1", note, review)
    assert [c["text"] for c in content["chief_complaints"]] == ["She has headache and vomiting for two days."]
    assert content["history_of_present_illness"]["text"] == "She has headache and vomiting for two days."


def test_a_complaint_that_mentions_age_is_kept():
    from app.services.report_templates import _identity_only

    assert _identity_only("Age uh patient age is 45 and he is a male.")
    assert not _identity_only("A 45-year-old male is having fever and cough.")


def test_voice_ward_round_proposes_a_task_for_each_spoken_plan_sentence():
    note = _note(present_illness="Patient better.", plan_of_management="Repeat electrolytes tomorrow. Continue IV fluids urgently.")
    content, _ = _generate("F3", note)
    tasks = content["proposed_tasks"]
    assert [t["title"] for t in tasks] == ["Repeat electrolytes tomorrow", "Continue IV fluids urgently"]
    assert tasks[0]["priority"] == "routine" and tasks[1]["priority"] == "urgent"
    assert all(t["detail"].startswith("Said on the round:") for t in tasks)


def test_voice_ward_round_without_a_plan_proposes_no_task():
    content, _ = _generate("F3", _note(present_illness="Patient comfortable."))
    assert content["proposed_tasks"] == []
