"""Authorization Phase 4 Step 4, AZ-02 under D-AZ-06 (2026-12-29): Senior Doctor and Admin accounts are recovered by the
operator command line only. An Admin in the app cannot issue them a reset code or reset their authenticator (403,
logged), so one Admin cannot take over a signing or Admin account. The operator gives a reason and their name, which
are audited with the server account. Junior Doctor and Nurse accounts keep the Admin flow.

Test-only passwords below are labelled test values; none is a real credential."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app import issue_reset_code, reset_mfa
from app.db import SessionLocal
from app.main import app
from app.models import MfaFactor, PasswordResetCode, UserSession
from app.services import password_reset

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .test_phase2_mfa_and_accounts import (CSRF, _as, _fresh, _issue, _use, audit, browser, enrol, events,  # noqa: F401
                                           mfa_on, reauth, second_admin, signed_in)

PASSPHRASE = "test-only quiet orchid lantern beside the river"
REASON, OPERATOR = "Lost phone, identity confirmed in person", "IT on-call (test)"
FLAGS = ["--reason", REASON, "--operator", OPERATOR]


@pytest.fixture(autouse=True)
def _no_init_db(monkeypatch):
    monkeypatch.setattr(issue_reset_code, "init_db", lambda: None)
    monkeypatch.setattr(reset_mfa, "init_db", lambda: None)


def _codes(user_id: str) -> int:
    with SessionLocal() as db:
        return db.query(PasswordResetCode).filter(PasswordResetCode.user_id == user_id).count()


def _sessions() -> int:
    with SessionLocal() as db:
        return db.query(UserSession).count()


def _printed_code(capsys) -> str:
    return capsys.readouterr().out.strip().splitlines()[-1]


# ---------- the browser cannot recover a Senior Doctor or Admin account ----------

@pytest.mark.parametrize("target", [SENIOR, ADMIN])
def test_an_admin_in_the_app_cannot_recover_a_senior_or_admin_account(client, browser, mfa_on, second_admin, events, target):
    victim = signed_in(browser, target)
    enrol(victim)
    admin_id = second_admin if target == ADMIN else ADMIN  # never one's own account
    for path in ("reset-code", "mfa-reset"):
        refused = _as(client, admin_id, f"/api/accounts/{target}/{path}")
        assert refused.status_code == 403 and refused.json()["detail"] == password_reset.OPERATOR_ONLY
    refusals = [e for e in events() if e["event"] == "access_denied"]
    assert [(e["rule"], e["account"], e["action"]) for e in refusals] == [("operator_only", admin_id, "manage_accounts")] * 2
    assert _codes(target) == 0  # nothing issued
    with SessionLocal() as db:
        assert db.get(MfaFactor, target).confirmed_at is not None  # nothing reset
    assert victim.get("/api/auth/me").status_code == 200  # their session is untouched


def test_the_refusal_holds_with_a_real_session_and_a_fresh_password(browser):
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    assert admin.post(f"/api/accounts/{SENIOR}/reset-code", headers=CSRF).status_code == 403
    assert admin.post(f"/api/accounts/{SENIOR}/mfa-reset", headers=CSRF).status_code == 403
    assert _codes(SENIOR) == 0


def test_the_service_refuses_an_admin_issued_code_for_a_senior_account():
    from app.errors import UserFacingError
    from app.services import identity

    with SessionLocal() as db, pytest.raises(UserFacingError):
        password_reset.issue(db, identity.DIRECTORY[SENIOR], identity.DIRECTORY[ADMIN])
    assert _codes(SENIOR) == 0


def test_the_accounts_list_marks_operator_only_accounts(client):
    rows = {r["id"]: r for r in client.get("/api/accounts", headers={"X-User-Id": ADMIN}).json()["accounts"]}
    assert {uid: rows[uid]["operator_only"] for uid in (ADMIN, SENIOR, JUNIOR, NURSE)} == {
        ADMIN: True, SENIOR: True, JUNIOR: False, NURSE: False}


def test_no_http_route_recovers_through_the_operator_path():
    paths = {p for p in app.openapi()["paths"] if p.startswith("/api/accounts")}
    assert paths == {"/api/accounts", "/api/accounts/{user_id}/reset-code", "/api/accounts/{user_id}/mfa-reset"}


# ---------- Junior Doctor and Nurse keep the Admin flow ----------

@pytest.mark.parametrize("target", [JUNIOR, NURSE])
def test_junior_and_nurse_authenticator_reset_in_the_app_still_works(browser, mfa_on, target):
    enrol(signed_in(browser, target))
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    assert admin.post(f"/api/accounts/{target}/mfa-reset", headers=CSRF).status_code == 200
    assert audit("mfa_reset")[-1].entity_id == target


@pytest.mark.parametrize("target", [JUNIOR, NURSE])
def test_an_admin_issued_code_for_junior_or_nurse_still_works(browser, target):
    code = _issue(signed_in(browser, ADMIN), target)
    assert _use(browser(), target, code, PASSPHRASE).status_code == 200
    assert audit("password_reset")[-1].meta["issued_by"] == ADMIN


# ---------- the operator command line ----------

def test_the_operator_recovers_a_senior_account_with_a_reason_and_their_name(browser, capsys):
    victim = signed_in(browser, SENIOR)
    before = _sessions()
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0
    code = _printed_code(capsys)
    assert _sessions() == before  # issuing signs nobody in: the operator gets no session or role
    issued = audit("password_reset_code_issued")[-1]
    assert (issued.entity_id, issued.actor_type, issued.actor_name) == (SENIOR, "system", "Operator command line")
    assert issued.meta["reason"] == REASON and issued.meta["operator"] == OPERATOR and "os_account" in issued.meta
    assert issued.created_at is not None  # the time of the recovery
    assert code not in str(issued.meta) and code.replace("-", "") not in str(issued.meta)  # never the code
    assert _use(browser(), SENIOR, code, PASSPHRASE).status_code == 200  # the person chooses the password
    used = audit("password_reset")[-1]
    assert used.entity_id == SENIOR and used.meta["issued_by"] == password_reset.OPERATOR and used.meta["sessions"] == "revoked"
    assert victim.get("/api/auth/me").status_code == 401  # every earlier session of the person ended
    assert _use(browser(), SENIOR, code, PASSPHRASE + " again").status_code == 400  # replay refused


@pytest.mark.parametrize("target", [SENIOR, ADMIN])
def test_the_operator_needs_a_reason_and_a_name_for_a_privileged_account(target, capsys):
    for args in ([target], [target, "--reason", REASON], [target, "--operator", OPERATOR],
                 [target, "--reason", "short", "--operator", OPERATOR], [target, "--reason", REASON, "--operator", "x"]):
        assert issue_reset_code.main(args) == 1, args
        assert reset_mfa.main(args) == 1, args
    assert "nothing was" in capsys.readouterr().err
    assert _codes(target) == 0
    assert not [e for e in audit("mfa_reset") if e.entity_id == target]


def test_the_operator_resets_a_senior_authenticator_with_the_reason_audited(browser, mfa_on):
    victim = signed_in(browser, SENIOR)
    enrol(victim)
    assert reset_mfa.main([SENIOR, "--identity-check", "In person, hospital ID badge checked", *FLAGS]) == 0
    entry = audit("mfa_reset")[-1]
    assert entry.entity_id == SENIOR and entry.actor_name == "Operator command line"
    assert (entry.meta["reason"], entry.meta["operator"], entry.meta["identity_check"]) == (
        REASON, OPERATOR, "In person, hospital ID badge checked")
    with SessionLocal() as db:
        assert db.get(MfaFactor, SENIOR).secret_enc is None
    assert victim.get("/api/auth/me").status_code == 401


def test_the_operator_command_refuses_wrong_usage_and_unknown_people(monkeypatch):
    from app.services import identity

    for bad in ([], [SENIOR, NURSE], [SENIOR, "--reason"], [SENIOR, "--unknown", "x"],
                [SENIOR, "--reason", REASON, "--reason", REASON, "--operator", OPERATOR]):
        assert issue_reset_code.main(bad) == 2, bad
        assert reset_mfa.main(bad) == 2, bad
    assert issue_reset_code.main(["nobody", *FLAGS]) == 1
    monkeypatch.delitem(identity.DIRECTORY, JUNIOR)  # not in this hospital's active directory (left, or another hospital)
    assert issue_reset_code.main([JUNIOR, *FLAGS]) == 1 and reset_mfa.main([JUNIOR, *FLAGS]) == 1
    assert _codes(JUNIOR) == 0


def test_an_operator_code_expires(browser, capsys):
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0
    code = _printed_code(capsys)
    with SessionLocal() as db:
        for row in db.query(PasswordResetCode).filter(PasswordResetCode.user_id == SENIOR):
            shift = timedelta(minutes=password_reset.RESET_CODE_MINUTES, seconds=1)  # schema: expires after created
            row.created_at, row.expires_at = row.created_at - shift, row.expires_at - shift
        db.commit()
    assert _use(browser(), SENIOR, code, PASSPHRASE).status_code == 400


def test_junior_and_nurse_operator_recovery_needs_no_reason_but_keeps_one_given(capsys):
    assert issue_reset_code.main([NURSE]) == 0  # unchanged onboarding use
    assert "reason" not in audit("password_reset_code_issued")[-1].meta
    assert issue_reset_code.main([JUNIOR, *FLAGS]) == 0
    assert audit("password_reset_code_issued")[-1].meta["reason"] == REASON


# ---------- the server account is asked of the operating system (review finding 2) ----------

def test_the_server_account_ignores_spoofed_environment_variables(monkeypatch, capsys):
    real = reset_mfa.os_account()
    assert real  # this test machine has a process identity
    for name in ("USER", "LOGNAME", "USERNAME", "LNAME"):
        monkeypatch.setenv(name, "spoofed-operator")
    assert reset_mfa.os_account() == real
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0
    assert audit("password_reset_code_issued")[-1].meta["os_account"] == real


def test_the_server_account_is_none_when_the_system_cannot_say(monkeypatch):
    import os

    if os.name == "posix":
        import pwd

        monkeypatch.setattr(pwd, "getpwuid", lambda _uid: (_ for _ in ()).throw(KeyError("no such uid")))
    else:
        monkeypatch.setattr(os, "getlogin", lambda: (_ for _ in ()).throw(OSError("no login")))
    monkeypatch.setenv("USER", "spoofed-operator")
    monkeypatch.setenv("USERNAME", "spoofed-operator")
    assert reset_mfa.os_account() is None  # no fallback to the environment


def test_without_a_server_account_privileged_recovery_is_refused(monkeypatch, capsys):
    for module in (issue_reset_code, reset_mfa):
        monkeypatch.setattr(module, "os_account", lambda: None)
    for target in (SENIOR, ADMIN):
        assert issue_reset_code.main([target, *FLAGS]) == 1
        assert reset_mfa.main([target, *FLAGS]) == 1
        assert _codes(target) == 0
        assert not [e for e in audit("mfa_reset") if e.entity_id == target]
    assert "could not be determined" in capsys.readouterr().err
    assert issue_reset_code.main([JUNIOR, *FLAGS]) == 0  # Junior and Nurse are unchanged
    assert "os_account" not in audit("password_reset_code_issued")[-1].meta


# ---------- both recovery steps by one server account (review finding 4) ----------

def _both_steps(events) -> list[dict]:
    return [e for e in events() if e["event"] == "operator_both_steps"]


@pytest.mark.parametrize("first", ["code", "mfa"])
def test_both_steps_by_one_server_account_are_logged_not_refused(events, capsys, first):
    steps = [lambda: issue_reset_code.main([SENIOR, *FLAGS]), lambda: reset_mfa.main([SENIOR, *FLAGS])]
    if first == "mfa":
        steps.reverse()
    assert steps[0]() == 0
    assert _both_steps(events) == []  # one step alone is not reported
    assert steps[1]() == 0  # not refused
    [event] = _both_steps(events)
    done = "mfa_reset" if first == "code" else "password_reset_code_issued"
    assert {k: event[k] for k in ("account", "action", "os_account", "operator", "reason")} == {
        "account": SENIOR, "action": done, "os_account": reset_mfa.os_account(), "operator": OPERATOR, "reason": REASON}
    assert event["ts"] and event["tenant"]
    printed = capsys.readouterr().out
    code = next(line for line in printed.splitlines() if line.count("-") == 12)
    assert code not in str(event) and code.replace("-", "") not in str(event)  # never the code


def test_both_steps_by_different_server_accounts_or_for_junior_are_not_reported(events, monkeypatch):
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0
    monkeypatch.setattr(reset_mfa, "os_account", lambda: "another-server-account")
    assert reset_mfa.main([SENIOR, *FLAGS]) == 0
    assert issue_reset_code.main([JUNIOR, *FLAGS]) == 0 and reset_mfa.main([JUNIOR, *FLAGS]) == 0
    assert _both_steps(events) == []


def test_both_steps_more_than_24_hours_apart_are_not_reported(events, monkeypatch):
    assert issue_reset_code.main([ADMIN, *FLAGS]) == 0
    later = password_reset.utcnow() + timedelta(hours=24, minutes=1)
    monkeypatch.setattr(password_reset, "utcnow", lambda: later)
    assert reset_mfa.main([ADMIN, *FLAGS]) == 0
    assert _both_steps(events) == []
