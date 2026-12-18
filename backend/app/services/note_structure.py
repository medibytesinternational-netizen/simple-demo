"""Turn MediBytes' raw transcript into the six-section note the report templates read.

MediBytes' audio API returns plain text only. The hospital-format screens (OPD, admission,
round, progress, referral, discharge) are built from six sections, so the app splits the
transcript into them here, once per recording, and stores the result with the job.

The sections only ever hold the speaker's own words: nothing is added, and a section that was
not spoken stays empty. Live mode asks the language model to sort the sentences; the answer is
rejected if it contains any word the speaker did not say. Cached mode (and any live failure)
uses fixed cue words.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from ..config import settings
from sqlalchemy.orm import Session

from . import llm, outside_ai
from .identity import current_patient_id
from .medibytes_note import NOTE_FIELDS

# Cue words, checked in this order. A sentence goes to the first section it matches;
# anything else is the history of the present illness.
# shortcut: keyword matching misfiles a sentence that mixes topics; a live key uses the model instead.
_CUES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (field, re.compile(pattern, re.I))
    for field, pattern in (
        ("diet_instructions", r"\b(diet|eat|eating|food|foods|fluids?|salt|spicy|oily|sugar|sweets?|drink|drinking|meals?)\b"),
        (
            "plan_of_management",
            r"\b(plan|advise[ds]?|start(?:ed)?|prescribe[ds]?|continue[ds]?|stop(?:ped)?|review|follow[- ]?up|refer(?:red)?|"
            r"x[- ]?ray|ct|mri|ecg|ultrasound|scan|tablets?|syrup|injection|mg|repeat|admit(?:ted)?|send|get)\b",
        ),
        (
            "general_instructions",
            r"\b(allerg\w*|return|come back|rest|report|call|emergency|precautions?|warning|advice)\b",
        ),
        (
            "examination_findings",
            r"\b(examination|on exam|o/e|bp|blood pressure|pulse|temperature|spo2|heart rate|chest (?:is )?clear|abdomen|"
            r"auscultation|tender|tenderness|swelling|crepitations?|wheeze|wheezing|murmur|afebrile|vitals?|oriented)\b",
        ),
        (
            "previous_diagnosis",
            r"\b(known case|history of|past history|previously|diagnosed|diabet\w*|hypertens\w*|k/c|thyroid|asthma)\b",
        ),
    )
)
# Statements that reverse meaning or carry a dose are what speech recognition most often gets wrong.
_RISKY = re.compile(r"\b(no|not|denies|deny|without|never|negative|nil)\b|\d\s*(mg|ml|mcg|units?|tablets?)\b|\bmg\b", re.I)


class _ReviewItem(BaseModel):
    section: str
    text: str


class _NoteOut(BaseModel):
    present_illness: str = ""
    examination_findings: str = ""
    previous_diagnosis: str = ""
    plan_of_management: str = ""
    diet_instructions: str = ""
    general_instructions: str = ""
    needs_review: list[_ReviewItem] = Field(default_factory=list)


_PROMPT = (
    "You sort a doctor's dictated transcript into six sections. Use ONLY the speaker's own words: copy sentences "
    "or phrases exactly, never add, correct, translate or summarise, and never use outside knowledge.\n"
    "- present_illness: symptoms, duration and complaints, including denied symptoms exactly as spoken.\n"
    "- examination_findings: vitals and examination findings.\n"
    "- previous_diagnosis: past history and earlier diagnoses.\n"
    "- plan_of_management: tests, medicines with dose and frequency, follow-up, referrals.\n"
    "- diet_instructions: only diet, food or fluid advice actually spoken.\n"
    "- general_instructions: allergy statements and other spoken advice.\n"
    "A section that was not spoken must be an empty string. Split the transcript at its sentence boundaries and put "
    "EVERY sentence, unchanged and in order, in exactly one section. Omit nothing, even a sentence that seems "
    "unimportant, and never split, merge or reword a sentence.\n"
    "needs_review lists {section, text} for any phrase that is a negation (no, denies, not), a dose, a drug name, "
    "a number or unclear, copied exactly. It is a warning list for the clinician, not evidence."
)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.?!])\s+|\n+", text) if part.strip()]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _normal(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _cached(text: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    parts: dict[str, list[str]] = {field: [] for field in NOTE_FIELDS}
    review: list[dict[str, str]] = []
    for sentence in _sentences(text):
        section = next((field for field, cue in _CUES if cue.search(sentence)), "present_illness")
        parts[section].append(sentence)
        if _RISKY.search(sentence):
            review.append({"section": section, "text": sentence})
    return {field: " ".join(items) for field, items in parts.items()}, review


def _live(text: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    raw, _usage = llm._live_call("F1", _PROMPT, {"transcript": text}, _NoteOut)
    out = _NoteOut.model_validate(raw)
    note = {field: getattr(out, field).strip() for field in NOTE_FIELDS}
    heard = _words(text)
    invented = [field for field, value in note.items() if not _words(value) <= heard]
    if invented:
        raise ValueError(f"sections contain words that were not spoken: {', '.join(invented)}")
    # Nothing spoken may be lost either: each sentence must survive whole in some section.
    # shortcut: a model that splits or rewords a sentence fails this and falls back to the cue-word sorter.
    kept = [f" {_normal(value)} " for value in note.values()]
    lost = [s for s in _sentences(text) if not any(f" {_normal(s)} " in section for section in kept)]
    if lost:
        raise ValueError(f"sentences missing from the sections: {len(lost)}")
    review = [{"section": item.section, "text": item.text} for item in out.needs_review if item.section in NOTE_FIELDS]
    return note, review


def transcript_to_note(text: str, db: Session | None = None) -> tuple[dict[str, str], list[dict[str, str]]]:
    """(six sections, needs_review) for a raw transcript. Given the session, a model call is recorded in the audit trail."""
    if settings.effective_llm_mode == "live":
        result = None
        try:
            result = _live(text)
        except Exception:
            pass
        if db is not None:
            outside_ai.record_call(
                db, service=outside_ai.llm_service(), purpose="transcript_to_note", patient_id=current_patient_id() or None,
                outcome="sent" if result else "fell_back_to_cached", model=settings.active_model, characters=len(text),
            )
        if result:
            return result
    return _cached(text)

