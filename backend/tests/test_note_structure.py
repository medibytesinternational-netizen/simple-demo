"""The raw MediBytes transcript is sorted into the six sections without adding or losing speech."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import note_structure
from app.services.medibytes_note import NOTE_FIELDS

SPOKEN = (
    "Fifty two year old male with three days of fever and cough. Denies vomiting. "
    "Known case of diabetes. On examination the chest is clear. "
    "Plan chest x ray and review in one week. Avoid spicy food. No known drug allergy."
)


def _live(monkeypatch, answer=None, error=None):
    monkeypatch.setattr(note_structure, "settings", SimpleNamespace(effective_llm_mode="live"))

    def call(*_args):
        if error:
            raise error
        return answer, {}

    monkeypatch.setattr(note_structure.llm, "_live_call", call)


def test_cue_words_sort_each_sentence_into_one_section(monkeypatch):
    monkeypatch.setattr(note_structure, "settings", SimpleNamespace(effective_llm_mode="cached"))
    note, review = note_structure.transcript_to_note(SPOKEN)
    assert set(note) == set(NOTE_FIELDS)
    assert note["present_illness"] == "Fifty two year old male with three days of fever and cough. Denies vomiting."
    assert note["previous_diagnosis"] == "Known case of diabetes."
    assert note["examination_findings"] == "On examination the chest is clear."
    assert note["plan_of_management"] == "Plan chest x ray and review in one week."
    assert note["diet_instructions"] == "Avoid spicy food."
    assert note["general_instructions"] == "No known drug allergy."
    # Every spoken sentence is kept exactly once, nothing is added.
    assert " ".join(note.values()).split() and sorted(" ".join(note.values()).split()) == sorted(SPOKEN.split())


def test_negations_and_doses_are_flagged_for_the_clinician(monkeypatch):
    monkeypatch.setattr(note_structure, "settings", SimpleNamespace(effective_llm_mode="cached"))
    _, review = note_structure.transcript_to_note("Denies vomiting. Start paracetamol 500 mg twice daily. Chest pain since morning.")
    assert [item["text"] for item in review] == ["Denies vomiting.", "Start paracetamol 500 mg twice daily."]
    assert {item["section"] for item in review} == {"present_illness", "plan_of_management"}


def test_a_section_that_was_not_spoken_stays_empty(monkeypatch):
    monkeypatch.setattr(note_structure, "settings", SimpleNamespace(effective_llm_mode="cached"))
    note, _ = note_structure.transcript_to_note("Cough for two weeks.")
    assert note["present_illness"] == "Cough for two weeks."
    assert all(note[field] == "" for field in NOTE_FIELDS if field != "present_illness")


def test_live_sorting_is_used_when_it_keeps_every_sentence_and_adds_nothing(monkeypatch):
    answer = {
        "present_illness": "Fifty two year old male with three days of fever and cough. Denies vomiting.",
        "examination_findings": "On examination the chest is clear.",
        "previous_diagnosis": "Known case of diabetes.",
        "plan_of_management": "Plan chest x ray and review in one week.",
        "diet_instructions": "Avoid spicy food.",
        "general_instructions": "No known drug allergy.",
        "needs_review": [{"section": "present_illness", "text": "Denies vomiting."}, {"section": "bogus", "text": "dropped"}],
    }
    _live(monkeypatch, answer)
    note, review = note_structure.transcript_to_note(SPOKEN)
    assert note["general_instructions"] == "No known drug allergy."
    assert review == [{"section": "present_illness", "text": "Denies vomiting."}]


@pytest.mark.parametrize(
    "mutation",
    [
        {"plan_of_management": "Plan chest x ray, start amoxicillin and review in one week."},  # a word nobody said
        {"present_illness": "Fifty two year old male with three days of fever and cough."},  # a sentence was dropped
    ],
)
def test_live_sorting_that_invents_or_drops_speech_falls_back_to_the_cue_words(monkeypatch, mutation):
    answer = {
        "present_illness": "Fifty two year old male with three days of fever and cough. Denies vomiting.",
        "examination_findings": "On examination the chest is clear.",
        "previous_diagnosis": "Known case of diabetes.",
        "plan_of_management": "Plan chest x ray and review in one week.",
        "diet_instructions": "Avoid spicy food.",
        "general_instructions": "No known drug allergy.",
        **mutation,
    }
    _live(monkeypatch, answer)
    note, _ = note_structure.transcript_to_note(SPOKEN)
    assert note["plan_of_management"] == "Plan chest x ray and review in one week."
    assert note["present_illness"].endswith("Denies vomiting.")


def test_a_dropped_one_word_sentence_is_not_hidden_inside_a_longer_word_or_phrase(monkeypatch):
    spoken = "Fever. No. Known drug allergy to penicillin."
    # "Fever." and "No." survive only as fragments of other sentences' words; "No" is inside "Known".
    _live(monkeypatch, {"present_illness": "Fever.", "general_instructions": "Known drug allergy to penicillin."})
    note, _ = note_structure.transcript_to_note(spoken)
    assert "No." in " ".join(note.values())  # the cue-word fallback kept every sentence


def test_a_failed_live_call_falls_back_to_the_cue_words(monkeypatch):
    _live(monkeypatch, error=RuntimeError("provider down"))
    note, _ = note_structure.transcript_to_note(SPOKEN)
    assert note["diet_instructions"] == "Avoid spicy food."
