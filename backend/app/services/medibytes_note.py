"""Validation and presentation helpers for MediBytes' six-section note payload."""

from __future__ import annotations

from typing import Any


NOTE_SECTIONS = (
    ("present_illness", "Present illness"),
    ("examination_findings", "Examination findings"),
    ("previous_diagnosis", "Previous diagnosis"),
    ("plan_of_management", "Plan of management"),
    ("diet_instructions", "Diet instructions"),
    ("general_instructions", "General instructions"),
)
NOTE_FIELDS = tuple(field for field, _ in NOTE_SECTIONS)


def format_note_sections(note: dict[str, str]) -> str:
    """Make the exact six fields readable without adding facts or filler."""
    return "\n\n".join(f"{label}:\n{note[field]}" for field, label in NOTE_SECTIONS)


def note_segments(note: dict[str, str]) -> list[dict[str, Any]]:
    """Expose only non-empty source text; the API provides no per-section timestamps."""
    segments = []
    for index, (field, label) in enumerate(NOTE_SECTIONS, start=1):
        value = note[field]
        if not value.strip():
            continue
        segments.append(
            {
                "segment_id": f"seg_{index}",
                "index": index,
                "speaker": "MediBytes",
                "section": field,
                "text": value,
                "label": label,
            }
        )
    return segments
