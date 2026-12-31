"""ASVS 8.1.1: the tracked authorization document's role x action table is the code's PERMISSIONS table, exactly.
A permission changed in one place and not the other fails here."""

from __future__ import annotations

import re
from pathlib import Path

from app.services.identity import PERMISSIONS, SYSTEM_ROLE

DOC = Path(__file__).resolve().parents[2] / "docs" / "security" / "Authorization_Rules.md"
COLUMNS = ["doctor", "senior_doctor", "junior_doctor", "nurse", SYSTEM_ROLE]


def _documented() -> dict[str, set[str]]:
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if match := re.fullmatch(r"\| `([a-z_]+)` \| (.+) \|", line.strip()):
            cells = [c.strip() for c in match.group(2).split("|")]
            if len(cells) == len(COLUMNS) and set(cells) <= {"Yes", "—"}:
                rows[match.group(1)] = {role for role, cell in zip(COLUMNS, cells) if cell == "Yes"}
    return rows


def test_the_documented_matrix_is_exactly_the_permission_table():
    assert _documented() == {action: set(roles) for action, roles in PERMISSIONS.items()}


def test_the_document_states_that_care_team_enforcement_is_not_built():
    text = DOC.read_text(encoding="utf-8")
    assert "Not built." in text and "D-AZ-01" in text and "AZ-01" in text
