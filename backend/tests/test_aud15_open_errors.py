"""AUD-15: opening a generated document must never fail silently (checked in the page source; the pages themselves
were checked in a real browser, see AUD-15-REMEDIATION-REPORT.md)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _calls():
    for path in sorted(SRC.rglob("*.ts*")):
        if path.name == "api.ts":
            continue  # defines openStoredFile
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "openStoredFile(" in line:
                yield path.relative_to(SRC), number, line.strip()


def test_no_open_call_swallows_its_error():
    swallowed = [f"{p}:{n}" for p, n, line in _calls() if re.search(r"\.catch\(\s*\(\s*\)\s*=>\s*(undefined|\{\s*\})", line)]
    assert swallowed == []


def test_every_open_call_has_a_handler():
    # a .catch on the same line, or an await inside a try block (the next lines hold the catch)
    bare = [f"{p}:{n}" for p, n, line in _calls() if ".catch(" not in line and not line.startswith("await ")]
    assert bare == [], bare


def test_there_are_open_calls_to_check():
    assert len(list(_calls())) >= 5
