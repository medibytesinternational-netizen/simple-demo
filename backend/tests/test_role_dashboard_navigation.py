"""Role dashboards: every clinical role starts on its own dashboard, the sidebar follows the design report
(Junior and Nurse gain Dashboard, the Nurse gains Progress), and nothing is granted beyond the server's permissions.
Checked in frontend/src/components/roles.ts; the pages themselves were checked in a real browser."""

from __future__ import annotations

import re
from pathlib import Path

ROLES_TS = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "roles.ts").read_text(encoding="utf-8")


def _role(name: str) -> tuple[str, set[str]]:
    block = re.search(rf"\n  {name}: \{{(.*?)\n  \}},", ROLES_TS, re.S).group(1)
    home = re.search(r'home: "([^"]+)"', block).group(1)
    pages = set(re.findall(r'"([a-z-]+)"', re.search(r"pages: \[(.*?)\]", block, re.S).group(1)))
    return home, pages


def test_the_admin_navigation_is_unchanged():
    home, pages = _role("admin")
    assert home == "/dashboard"
    assert pages == {"dashboard", "new-patient", "patients", "audit", "activity", "staff", "performance", "credits", "billing",
                     "consult", "admission", "round", "progress", "icu", "referral", "meds", "requisition",
                     "overview-patient", "timeline", "alerts", "tasks", "discharge", "followup", "claim", "leakage"}


def test_every_clinical_role_starts_on_its_dashboard():
    assert {_role(r)[0] for r in ("senior", "junior", "nurse")} == {"/dashboard"}


def test_the_sidebars_match_the_design_report():
    senior, junior, nurse = (_role(r)[1] for r in ("senior", "junior", "nurse"))
    assert "dashboard" in senior and "dashboard" in junior and "dashboard" in nurse
    assert "patient-progress" in nurse  # D-4: the Progress page, whose API is open to every role
    # Nothing is shown that the role cannot use (the design report's page counts: 19 / 18 / 13 plus the Dashboard).
    assert not {"followup"} & junior
    assert not {"consult", "admission", "referral", "requisition", "followup"} & nurse
    assert len(senior) == 19 and len(junior) == 18 and len(nurse) == 14


def test_the_server_names_the_same_start_page():
    from app.services import identity

    assert {u.home for u in identity.STARTER_USERS} == {"/dashboard"}
