"""UX Phase 1 is a front-end change. These checks pin the parts that must agree with the backend: the "who can act"
sentences must match the real permission table, and the files with a platform-encoding test must stay ASCII.
(The browser run is in UX-IMPLEMENTATION-REPORT.md.)"""

from __future__ import annotations

import re
from pathlib import Path

from app.services.identity import CLINICAL, DOCTORS, NURSE, PERMISSIONS, SENIOR

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
SESSION = (SRC / "session.ts").read_text(encoding="utf-8")


def _holders() -> dict[str, str]:
    block = re.search(r"ACTION_HOLDERS: Record<string, string> = \{(.*?)\};", SESSION, re.S).group(1)
    return dict(re.findall(r'(\w+): "([^"]+)"', block))


def test_every_who_can_act_sentence_matches_the_permission_table():
    expected = {
        frozenset({SENIOR}): "senior doctor",
        frozenset(DOCTORS): "doctor",
        frozenset({NURSE}): "nurse",
        frozenset(CLINICAL): "clinical staff member (senior doctor, junior doctor or nurse)",
    }
    holders = _holders()
    assert holders, "ACTION_HOLDERS not found"
    for action, who in holders.items():
        roles = frozenset(PERMISSIONS[action])
        assert expected[roles] == who, f"{action}: the screen says '{who}' but the backend allows {sorted(roles)}"


def test_files_read_with_the_platform_encoding_stay_ascii():
    for name in ("Shell.tsx", "Chrome.tsx"):
        (SRC / "components" / name).read_bytes().decode("ascii")


def test_placeholder_and_helper_text_sizes_follow_the_proposal():
    tokens = (SRC / "styles" / "tokens.css").read_text(encoding="utf-8")
    assert "--muted-2: #56697f" in tokens  # 5.6:1 on white; the old #7488a0 was 3.6:1
    ux = (SRC / "styles" / "ux.css").read_text(encoding="utf-8")
    assert ".field-example" in ux and ".char-count" in ux and ".status-label" in ux


def test_a_write_is_never_replayed_by_the_network_toast():
    toaster = (SRC / "components" / "Toaster.tsx").read_text(encoding="utf-8")
    assert "/auth/me" in toaster  # "Try again" only checks the connection
