"""AUD-24 (the part that is a plain fix): signing out, or a session that ended, forgets the open patient so the next
person on this browser does not inherit it. Checked in the source and in a built browser run, see
AUD-24-REMEDIATION-REPORT.md."""

from __future__ import annotations

import re
from pathlib import Path

API = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")


def _body(start: str) -> str:
    begin = API.index(start)
    return API[begin : begin + 700]


def test_sign_out_forgets_the_open_patient():
    body = _body("export async function signOut()")
    assert re.search(r"finally\s*\{[^}]*session\.setPatient\(null\)[^}]*SIGNED_OUT_EVENT", body, re.S)


def test_an_ended_session_forgets_the_open_patient():
    body = _body("response.status === 401")
    assert "session.setPatient(null)" in body and "SIGNED_OUT_EVENT" in body
