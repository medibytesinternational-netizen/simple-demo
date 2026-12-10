from app.services.medibytes_note import format_note_sections, note_segments


NOTE = {
    "present_illness": "Symptoms described in the recording.",
    "examination_findings": "",
    "previous_diagnosis": "",
    "plan_of_management": "Follow-up stated.",
    "diet_instructions": "",
    "general_instructions": "",
}


def test_formats_all_six_sections_and_preserves_empty_sections():
    formatted = format_note_sections(NOTE)
    assert "Symptoms described in the recording." in formatted
    assert "Examination findings:\n\n" in formatted
    assert "Not documented" not in formatted


def test_segments_use_only_nonempty_fields_and_do_not_invent_timestamps():
    segments = note_segments(NOTE)
    assert len(segments) == 2
    assert {segment["section"] for segment in segments} == {"present_illness", "plan_of_management"}
    assert all("start_seconds" not in segment and "end_seconds" not in segment for segment in segments)
