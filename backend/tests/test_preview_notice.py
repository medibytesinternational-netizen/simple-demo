"""The Netlify preview has no /my-work data. It shows a plain notice there, and only there: a real build must still
show a real error. Checked in the source (the browser run is in ROLE-BASED-DASHBOARD-IMPLEMENTATION-REPORT.md)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
PARTS = (SRC / "features" / "roleDashboards" / "parts.tsx").read_text(encoding="utf-8")
DASHBOARD = (SRC / "pages" / "Dashboard.tsx").read_text(encoding="utf-8")


def test_the_notice_only_applies_in_a_preview_build():
    # DEMO_MODE is a build-time constant, so a real build never takes this branch.
    assert re.search(r"isPreviewGap = \(error: unknown\) => DEMO_MODE &&", PARTS)
    assert "requires the live MediBytes backend" in PARTS


def test_every_my_work_list_goes_through_the_notice():
    assert "isPreviewGap(error)) return <PreviewNotice />" in PARTS  # the shared Junior/Nurse lists
    assert "isPreviewGap(myWork.error) ? <PreviewNotice />" in DASHBOARD  # the Senior's task queue


def test_a_real_error_still_shows_the_error_banner():
    assert 'tone="danger" role="alert"' in PARTS and "This could not be loaded." in PARTS
    assert "The task queue could not be loaded." in DASHBOARD
