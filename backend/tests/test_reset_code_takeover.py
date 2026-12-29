"""One Admin must not be able to sign in as someone else with a reset code alone (Phase 2 report, gap M-A).

The code sets a password; if sign-in then asks for nothing more, whoever holds the code is that person. So an Admin
may issue one only for someone whose sign-in will ask for a second factor they already have.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from app.db import SessionLocal
from app.models import MfaBackupCode, MfaFactor, PasswordResetCode
from app.services import identity, login_limits, password_reset

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .test_phase2_mfa_and_accounts import (CSRF, NEW_PASSWORD, TEST_MFA_KEY, _use, browser, enrol, events,  # noqa: F401
                                           reauth, sign_in, signed_in, use_settings)


@pytest.fixture(autouse=True)
def _clean(client):
    login_limits.reset()
    yield
    login_limits.reset()
    with SessionLocal() as db:
        for model in (MfaBackupCode, MfaFactor, PasswordResetCode):
            db.query(model).delete()
        db.commit()


def _rule_on(monkeypatch, mode, roles=()):
    use_settings(monkeypatch, reset_code_requires_second_factor=True, mfa_mode=mode, mfa_required_roles=frozenset(roles),
                 mfa_encryption_key=TEST_MFA_KEY, mfa_encryption_key_id="test1")


def _ask(browser, who):
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    return admin.post(f"/api/accounts/{who}/reset-code", headers=CSRF)


# "enforce" with the role required is the setup step: the Admin would be the one enrolling a phone.
@pytest.mark.parametrize("mode, roles", [("off", ()), ("log", ()), ("enforce", ("nurse",))])
def test_no_code_for_someone_without_a_second_factor(browser, monkeypatch, events, mode, roles):
    _rule_on(monkeypatch, mode, roles)
    refused = _ask(browser, NURSE)
    assert refused.status_code == 403 and "app.issue_reset_code u_anita" in refused.json()["detail"]
    with SessionLocal() as db:
        assert db.query(PasswordResetCode).filter(PasswordResetCode.user_id == NURSE).count() == 0
    logged = [e for e in events() if e["event"] == "admin_separation_refused"]
    assert [(e["account"], e["actor"]) for e in logged] == [(NURSE, ADMIN)]


def test_an_enrolled_person_gets_a_code_and_is_still_asked_for_the_second_factor(browser, monkeypatch):
    _rule_on(monkeypatch, "log")  # a Junior: Senior and Admin recovery is operator-only (D-AZ-06)
    enrol(signed_in(browser, JUNIOR))
    issued = _ask(browser, JUNIOR)
    assert issued.status_code == 200, issued.text
    assert _use(browser(), JUNIOR, issued.json()["code"]).status_code == 200
    assert sign_in(browser(), JUNIOR, NEW_PASSWORD).json().get("mfa") == "verify"
    _rule_on(monkeypatch, "off")  # nobody is asked for a code any more, so the enrolled factor protects nothing
    assert _ask(browser, JUNIOR).status_code == 403


def test_the_operator_can_still_issue_one(browser, monkeypatch):
    _rule_on(monkeypatch, "off")
    with SessionLocal() as db:
        code, _ = password_reset.issue(db, identity.DIRECTORY[NURSE], None)
    assert _use(browser(), NURSE, code).status_code == 200


def test_the_rule_is_on_unless_switched_off():
    env = {**os.environ, "RESET_CODE_REQUIRES_SECOND_FACTOR": ""}
    answer = subprocess.run([sys.executable, "-c", "from app.config import settings; print(settings.reset_code_requires_second_factor)"],
                            env=env, capture_output=True, text=True, timeout=60)
    assert answer.stdout.strip() == "True", answer.stderr


def test_a_right_password_does_not_clear_wrong_code_attempts(browser, monkeypatch):
    use_settings(monkeypatch, mfa_mode="log", mfa_encryption_key=TEST_MFA_KEY, mfa_encryption_key_id="test1")
    page = signed_in(browser, SENIOR)
    enrol(page)
    answers = []
    for _ in range(12):
        answers.append(page.post("/api/auth/mfa/backup-codes", json={"code": "wrong-code"}, headers=CSRF).status_code)
        assert reauth(page).status_code == 200  # the password still works, and must not reset the count
    assert set(answers) == {400, 429} and answers[-1] == 429
