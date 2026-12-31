"""OWASP ASVS 5.0.0 V6 remediation: backup-code entropy (6.5.2), context-specific words (6.1.2, 6.2.11), an
unreadable breached list failing closed (6.2.12, audit L-1), equal work on the reset path (6.3.8), a reset never
bypassing an enrolled second factor (6.4.3), the production start-up notices (6.3.3); and the switches and features
that wait on the lead's decisions: the TOTP window (6.5.5), older backup codes (6.5.2), operator onboarding with
reset codes (6.4.1, 6.4.6), the identity check at an authenticator reset (6.4.4) and in-app notices (6.3.5, 6.3.7)."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import secrets

import pytest
from sqlalchemy import event

from app.config import security_notices, settings
from app.db import SessionLocal, engine
from app.errors import UserFacingError
from app.models import AuditEntry, MfaBackupCode, MfaFactor, PasskeyCredential, PasswordResetCode, UserNotice
from app.services import auth, login_limits, mfa, security_alerts, user_notices

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .test_phase2_mfa_and_accounts import (CSRF, NEW_PASSWORD, PASSWORD, TEST_MFA_KEY, _fresh, _issue, _list,  # noqa: F401
                                           _use, audit, browser, code_now, enrol, mfa_on, reauth, sign_in, signed_in,
                                           use_settings)

LONG_PASSPHRASE = "quiet orchid lantern beside the river"


@pytest.fixture(autouse=True)
def _no_second_factor_left_by_other_files():
    """The shared clean-up runs after each test; start from no factor whatever ran before this file."""
    with SessionLocal() as db:
        for model in (PasskeyCredential, MfaBackupCode, MfaFactor, UserNotice):
            db.query(model).delete()
        db.commit()


# ---------- 6.5.2 backup codes ----------

def test_new_backup_codes_carry_at_least_112_bits_and_work_once(browser, mfa_on):
    _, codes = enrol(signed_in(browser, SENIOR))
    assert mfa.BACKUP_CODE_BYTES * 8 >= 112
    assert all(len(code.replace("-", "")) == 24 for code in codes)  # 15 random bytes, base32
    for expected in (200, 401):
        page = browser()
        assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}
        assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == expected


def test_a_code_issued_before_the_change_still_works_once(browser, mfa_on):
    enrol(signed_in(browser, SENIOR))
    old = base64.b32encode(secrets.token_bytes(10)).decode()  # the earlier 80-bit format
    with SessionLocal() as db:
        db.add(MfaBackupCode(code_hash=hashlib.sha256(old.encode()).digest(), user_id=SENIOR, created_at=auth._now()))
        db.commit()
    for expected in (200, 401):
        page = browser()
        sign_in(page, SENIOR)
        assert page.post("/api/auth/login/mfa", json={"code": old}, headers=CSRF).status_code == expected


# ---------- 6.1.2 / 6.2.11 context-specific words ----------

@pytest.mark.parametrize("password", [
    "medibytes-medibytes!",          # the product name
    "MediBytesMediBytes2026",        # any case
    "arjun.rao.arjun.rao.1",         # the person's own name
    "u_arjun-u_arjun-u_arjun",       # the person's own id
])
def test_passwords_made_of_context_words_are_refused(password):
    with pytest.raises(UserFacingError, match="own name or user id"):
        auth.check_password_policy(password, SENIOR)


def test_a_long_passphrase_that_contains_a_context_word_is_accepted():
    assert auth.check_password_policy(f"arjun {LONG_PASSPHRASE}", SENIOR)
    assert auth.check_password_policy("medibytes " + LONG_PASSPHRASE, SENIOR)


def test_another_persons_name_is_not_a_context_word_for_you():
    assert auth.check_password_policy("arjun.rao.arjun.rao.1", JUNIOR)


def test_the_hospitals_configured_words_are_refused(monkeypatch):
    use_settings(monkeypatch, password_context_words=frozenset({"Sunrise Hospital", "cardiology"}))
    with pytest.raises(UserFacingError):
        auth.check_password_policy("sunrise hospitalcardiology", JUNIOR)


def test_context_words_cover_self_service_reset_codes_and_the_command_line(browser):
    page = signed_in(browser, JUNIOR)
    from .test_phase2_mfa_and_accounts import PASSWORD
    refused = page.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "kiran-patel-kiran-patel"},
                        headers=CSRF)
    assert refused.status_code == 400 and "own name" in refused.json()["detail"]
    code = _issue(signed_in(browser, ADMIN), JUNIOR)
    assert "own name" in _use(browser(), JUNIOR, code, "kiran-patel-kiran-patel").json()["detail"]
    assert _use(browser(), JUNIOR, code, LONG_PASSPHRASE).status_code == 200  # the refusal did not spend the code
    with SessionLocal() as db, pytest.raises(UserFacingError):
        auth.set_password(db, JUNIOR, "u_kiran-u_kiran-u_kiran")


# ---------- 6.2.12 / L-1 unreadable list ----------

def test_an_unreadable_list_refuses_a_reset_without_spending_the_code(browser, monkeypatch, tmp_path):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    use_settings(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=str(tmp_path / "gone.txt"))
    assert "cannot be checked" in _use(browser(), NURSE, code).json()["detail"]
    use_settings(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=_list(tmp_path, "something-else-entirely"))
    assert _use(browser(), NURSE, code).status_code == 200


# ---------- 6.3.8 equal work on the reset path ----------

def _reset_code_queries(page, username, code) -> int:
    seen = []

    def count(conn, cursor, statement, *args):
        if "password_reset_codes" in statement.lower():
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert _use(page, username, code).status_code == 400
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len(seen)


def test_unknown_names_and_malformed_codes_take_the_same_lookup_as_a_wrong_code(browser):
    well_formed_wrong = "-".join(["AAAA"] * 13)
    counts = {
        "known name, wrong code": _reset_code_queries(browser(), NURSE, well_formed_wrong),
        "unknown name": _reset_code_queries(browser(), "nobody-here", well_formed_wrong),
        "malformed code": _reset_code_queries(browser(), NURSE, "short"),
    }
    assert len(set(counts.values())) == 1 and counts["known name, wrong code"] >= 1, counts


# ---------- 6.4.3 a reset keeps the second factor ----------

def test_a_reset_code_does_not_bypass_an_enrolled_authenticator(browser, mfa_on):
    enrol(signed_in(browser, JUNIOR))
    code = _issue(signed_in(browser, ADMIN), JUNIOR)
    assert _use(browser(), JUNIOR, code, LONG_PASSPHRASE).status_code == 200
    login_limits.reset()
    assert sign_in(browser(), JUNIOR, LONG_PASSPHRASE).json() == {"mfa": "verify", "passkey": False}
    with SessionLocal() as db:
        assert db.query(PasswordResetCode).filter(PasswordResetCode.user_id == JUNIOR,
                                                  PasswordResetCode.used_at.is_(None)).count() == 0


# ---------- 6.3.3 production notices ----------

def test_production_warns_while_mfa_or_screening_is_not_enforced():
    from app.services.identity import ROLE_LABELS

    prod = dataclasses.replace(settings, medibytes_env="production")
    assert security_notices(dataclasses.replace(settings, medibytes_env="development", mfa_mode="off")) == []
    # MFA_MODE=off is refused at start-up in production now (D-AZ-05); the log stage is warned with its deadline
    log = security_notices(dataclasses.replace(prod, mfa_mode="log", mfa_log_until="2027-01-10", breached_passwords_mode="log"))
    assert any("MFA_MODE=log until 2027-01-10" in n for n in log)
    assert not any("Breached" in n for n in log)  # a missing or unenforced list now refuses the start (ASVS 5 remediation)
    partial = security_notices(dataclasses.replace(prod, mfa_mode="enforce", mfa_required_roles=frozenset({"doctor"})))
    assert any("leaves out" in n and "nurse" in n for n in partial)
    full = dataclasses.replace(prod, mfa_mode="enforce", mfa_required_roles=frozenset(ROLE_LABELS),
                               breached_passwords_mode="enforce", breached_passwords_file="list.txt",
                               password_context_words=frozenset({"stmarys"}), legacy_backup_codes_accepted=False,
                               totp_accept_previous_step=False)
    assert security_notices(full) == []


# ---------- 6.5.5 TOTP window switch (decision pending; default keeps the approved previous step) ----------

def test_the_previous_step_can_be_switched_off(monkeypatch):
    seed, now = mfa.new_seed(), mfa.current_step()
    monkeypatch.setattr(mfa, "current_step", lambda: now)
    assert mfa._matching_step(seed, mfa.totp(seed, now - 1), None) == now - 1  # default: approved roadmap
    monkeypatch.setattr(mfa, "settings", dataclasses.replace(settings, totp_accept_previous_step=False))
    assert mfa._matching_step(seed, mfa.totp(seed, now - 1), None) is None  # at most 30 seconds
    assert mfa._matching_step(seed, mfa.totp(seed, now), None) == now


# ---------- 6.5.2 older backup codes switch ----------

def test_older_backup_codes_can_be_refused_while_new_ones_still_work(browser, monkeypatch):
    use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset(), mfa_encryption_key=TEST_MFA_KEY,
                 mfa_encryption_key_id="test1", legacy_backup_codes_accepted=False)
    _, codes = enrol(signed_in(browser, SENIOR))
    old = base64.b32encode(secrets.token_bytes(10)).decode()
    with SessionLocal() as db:
        db.add(MfaBackupCode(code_hash=hashlib.sha256(old.encode()).digest(), user_id=SENIOR, created_at=auth._now()))
        db.commit()
    page = browser()
    sign_in(page, SENIOR)
    assert page.post("/api/auth/login/mfa", json={"code": old}, headers=CSRF).status_code == 401
    login_limits.reset()
    page = browser()
    sign_in(page, SENIOR)
    assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200


# ---------- 6.4.1 / 6.4.6 operator onboarding ----------

def test_the_operator_issues_a_reset_code_and_never_learns_the_password(browser, monkeypatch, capsys):
    from app import issue_reset_code

    monkeypatch.setattr(issue_reset_code, "init_db", lambda: None)
    assert issue_reset_code.main(["nobody"]) == 1
    assert issue_reset_code.main([NURSE]) == 0
    code = capsys.readouterr().out.strip().splitlines()[-1]
    with SessionLocal() as db:
        row = db.query(PasswordResetCode).filter(PasswordResetCode.user_id == NURSE, PasswordResetCode.used_at.is_(None)).one()
        assert row.issued_by == "operator" and code.replace("-", "").encode() not in row.code_hash
    issued = audit("password_reset_code_issued")[-1]
    assert issued.entity_id == NURSE and issued.actor_type == "system" and issued.actor_name == "Operator command line"
    assert _use(browser(), NURSE, code, LONG_PASSPHRASE).status_code == 200  # the person chooses the password
    assert _use(browser(), NURSE, code, LONG_PASSPHRASE + " again").status_code == 400  # single use
    assert code not in str(issued.meta)


def test_bootstrap_only_mode_limits_set_password_to_the_first_admin(monkeypatch):
    from app import set_password

    with SessionLocal() as db:
        assert set_password.bootstrap_refusal(db, NURSE) is None  # default off: unchanged behaviour
        monkeypatch.setattr(set_password, "settings", dataclasses.replace(settings, set_password_bootstrap_only=True))
        assert set_password.bootstrap_refusal(db, NURSE) == set_password.BOOTSTRAP_ONLY  # passwords exist (fixture)
        assert set_password.bootstrap_refusal(db, ADMIN) == set_password.BOOTSTRAP_ONLY
    monkeypatch.setattr(set_password, "init_db", lambda: None)
    monkeypatch.setattr(set_password.getpass, "getpass", lambda *_: pytest.fail("must refuse before asking"))
    assert set_password.main([NURSE]) == 1


def test_bootstrap_only_mode_allows_only_the_admin_when_nobody_has_a_password(monkeypatch):
    from app import set_password

    monkeypatch.setattr(set_password, "settings", dataclasses.replace(settings, set_password_bootstrap_only=True))

    class NobodyYet:  # the users-table query finds no password
        def scalars(self, _query):
            return type("R", (), {"first": staticmethod(lambda: None)})()

    assert set_password.bootstrap_refusal(NobodyYet(), ADMIN) is None
    assert set_password.bootstrap_refusal(NobodyYet(), NURSE) == set_password.BOOTSTRAP_ONLY


# ---------- 6.4.4 identity check recorded at an authenticator reset ----------

def test_an_admin_reset_records_the_identity_check(browser, mfa_on):
    enrol(signed_in(browser, JUNIOR))
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    url = f"/api/accounts/{JUNIOR}/mfa-reset"
    assert admin.post(url, json={"identity_check": "short"}, headers=CSRF).status_code == 400
    assert admin.post(url, json={"identity_check": "In person, hospital ID badge checked"}, headers=CSRF).status_code == 200
    assert audit("mfa_reset")[-1].meta["identity_check"] == "In person, hospital ID badge checked"


def test_the_identity_check_can_be_made_required_for_the_app_and_the_operator(browser, monkeypatch):
    use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset(), mfa_encryption_key=TEST_MFA_KEY,
                 mfa_encryption_key_id="test1", mfa_reset_requires_identity_check=True)
    from app import reset_mfa

    enrol(signed_in(browser, JUNIOR))
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    refused = admin.post(f"/api/accounts/{JUNIOR}/mfa-reset", headers=CSRF)
    assert refused.status_code == 400 and "confirmed" in refused.json()["detail"]
    with SessionLocal() as db:
        assert db.get(MfaFactor, JUNIOR).confirmed_at is not None  # nothing was reset
    monkeypatch.setattr(reset_mfa, "init_db", lambda: None)
    assert reset_mfa.main([JUNIOR]) == 1
    assert reset_mfa.main([JUNIOR, "--identity-check", "Video call with the ward manager present"]) == 0
    assert audit("mfa_reset")[-1].meta["identity_check"] == "Video call with the ward manager present"


# ---------- 6.3.5 / 6.3.7 in-app notices ----------

@pytest.fixture()
def notices_on(monkeypatch):
    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))


def _notices(page) -> list[dict]:
    security_alerts.flush()
    response = page.get("/api/auth/notices")
    assert response.status_code == 200, response.text
    return response.json()["notices"]


def test_notices_are_off_by_default(browser):
    page = signed_in(browser, JUNIOR)
    assert page.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": LONG_PASSPHRASE},
                     headers=CSRF).status_code == 200
    with SessionLocal() as db:
        assert db.query(UserNotice).count() == 0
    assert _notices(page) == []


def test_every_credential_change_tells_its_owner_and_who_did_it(browser, mfa_on, notices_on):
    page = signed_in(browser, JUNIOR)
    seed, codes = enrol(page)                                                     # mfa_enrolled, by self
    assert page.post("/api/auth/mfa/backup-codes", json={"code": codes[0]}, headers=CSRF).status_code == 200
    code = _issue(signed_in(browser, ADMIN), JUNIOR)                              # by an Admin
    assert _use(browser(), JUNIOR, code, LONG_PASSPHRASE).status_code == 200      # password_reset
    with SessionLocal() as db:                                                    # by the operator
        auth.set_password(db, JUNIOR, PASSWORD)
    login_limits.reset()
    seen = {(n["kind"], n["text"]) for n in _notices(browser_signed_in_with_mfa(browser, seed))}
    kinds = {kind for kind, _ in seen}
    assert {"mfa_enrolled", "mfa_backup_codes_replaced", "password_reset_code_issued", "password_reset",
            "password_change"} <= kinds
    texts = dict(seen)
    assert "by an Admin" in texts["password_reset_code_issued"] and "by the server operator" in texts["password_change"]
    assert all("If this was not you" in t for t in texts.values())
    assert not any(PASSWORD in t or LONG_PASSPHRASE in t for t in texts.values())


def browser_signed_in_with_mfa(browser, seed):
    page = browser()
    assert sign_in(page, JUNIOR).json() == {"mfa": "verify", "passkey": False}
    with SessionLocal() as db:
        db.query(MfaFactor).filter(MfaFactor.user_id == JUNIOR).update({"last_step": None})  # allow the current step again
        db.commit()
    assert page.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF).status_code == 200
    return page


def test_an_authenticator_reset_tells_its_owner(browser, mfa_on, notices_on):
    enrol(signed_in(browser, JUNIOR))
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    assert admin.post(f"/api/accounts/{JUNIOR}/mfa-reset", headers=CSRF).status_code == 200
    login_limits.reset()
    kinds = {n["kind"]: n["text"] for n in _notices(signed_in(browser, JUNIOR))}
    assert "by an Admin" in kinds["mfa_reset"]


def test_notices_are_shown_to_and_dismissed_by_their_owner_only(browser, notices_on):
    junior = signed_in(browser, JUNIOR)
    assert junior.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": LONG_PASSPHRASE},
                       headers=CSRF).status_code == 200
    mine = _notices(junior)
    assert [n["kind"] for n in mine] == ["password_change"]
    nurse = signed_in(browser, NURSE)
    assert _notices(nurse) == []                                                  # nobody else sees it
    assert nurse.post("/api/auth/notices/dismiss", json={"id": mine[0]["id"]}, headers=CSRF).status_code == 404
    assert nurse.post("/api/auth/notices/dismiss", json={"id": "ntc_nothing"}, headers=CSRF).status_code == 404
    assert len(_notices(junior)) == 1                                             # still open
    assert junior.post("/api/auth/notices/dismiss", json={"id": mine[0]["id"]}, headers=CSRF).status_code == 200
    assert _notices(junior) == []
    assert browser().get("/api/auth/notices").status_code == 401                  # signed out


def test_failed_attempts_on_a_real_account_make_one_counting_notice(browser, mfa_on, notices_on):
    seed, _ = enrol(signed_in(browser, SENIOR))
    for _ in range(3):
        assert sign_in(browser(), SENIOR, "a-wrong-password-of-length").status_code == 401
    assert sign_in(browser(), "no-such-person", "a-wrong-password-of-length").status_code == 401
    page = browser()
    assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}
    assert page.post("/api/auth/login/mfa", json={"code": "000000" if code_now(seed) != "000000" else "111111"},
                     headers=CSRF).status_code == 401
    security_alerts.flush()
    with SessionLocal() as db:
        rows = {row.kind: row.count for row in db.query(UserNotice).filter(UserNotice.user_id == SENIOR)}
        assert db.query(UserNotice).filter(UserNotice.user_id != SENIOR,
                                           UserNotice.kind == user_notices.FAILED_SIGN_INS).count() == 0
    assert rows[user_notices.FAILED_SIGN_INS] == 3 and rows[user_notices.FAILED_SECOND_STEP] == 1


def test_a_notice_that_cannot_be_written_never_changes_a_sign_in(browser, notices_on, monkeypatch):
    def broken():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(user_notices, "SessionLocal", broken)
    assert sign_in(browser(), NURSE, "a-wrong-password-of-length").status_code == 401
    security_alerts.flush()
    login_limits.reset()
    assert "user" in sign_in(browser(), NURSE).json()


def test_an_unknown_notices_setting_refuses_to_start():
    from app.config import startup_problems

    problems = startup_problems(dataclasses.replace(settings, user_notices="maybe"), under_pytest=True)
    assert any("USER_NOTICES" in p for p in problems)


# ---------- 6.2.4 / 6.2.12 building the approved list file ----------

def test_the_list_builder_keeps_policy_length_passwords_and_merges_sorted_hash_files(tmp_path, monkeypatch, capsys):
    from app import build_password_list
    from app.services import breached_passwords

    common_long, common_short = "correcthorsebatterystaple", "password123"
    fullwidth = "ｆｕｌｌｗｉｄｔｈｐａｓｓｗｏｒｄ１２"  # NFKC: fullwidthpassword12 (20 characters)
    plain = tmp_path / "common.txt"
    plain.write_text(f"{common_long}\n{common_short}\r\n{common_long}\n{fullwidth}\n", encoding="utf-8-sig")  # BOM: Notepad-saved lists
    breached = sorted(hashlib.sha1(p.encode()).hexdigest().upper() for p in ("a-breached-passphrase-1", common_long))
    pwned = tmp_path / "pwned.txt"
    pwned.write_text("".join(f"{d}:{i + 3}\n" for i, d in enumerate(breached)))
    out = tmp_path / "list.txt"
    assert build_password_list.main([str(out), "--plain", str(plain), "--sha1", str(pwned)]) == 0
    lines = out.read_text().splitlines()
    assert lines == sorted(set(lines)) and len(lines) == 3          # sorted, de-duplicated
    assert common_short not in capsys.readouterr().out               # nothing echoed
    for password, expected in ((common_long, True), ("fullwidthpassword12", True), ("a-breached-passphrase-1", True),
                               (common_short, False), (LONG_PASSPHRASE, False)):
        assert breached_passwords.in_list(str(out), password) is expected, password
    use_settings(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=str(out))
    with pytest.raises(UserFacingError, match="breach"):
        auth.check_password_policy(common_long, JUNIOR)


def test_the_list_builder_refuses_an_unsorted_or_malformed_hash_file(tmp_path):
    from app import build_password_list

    bad = tmp_path / "bad.txt"
    bad.write_text("F" * 40 + "\n" + "0" * 40 + "\n")
    assert build_password_list.main([str(tmp_path / "o.txt"), "--sha1", str(bad)]) == 1
    bad.write_text("not-a-hash\n")
    assert build_password_list.main([str(tmp_path / "o.txt"), "--sha1", str(bad)]) == 1
    assert build_password_list.main([str(tmp_path / "o.txt")]) == 2
    assert build_password_list.main([str(tmp_path / "o.txt"), "--other", "x"]) == 2


# ---------- 6.3.8 the timing tool for a production-like host ----------

def _timing_tool():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "tools" / "measure_auth_timing.py"
    spec = importlib.util.spec_from_file_location("measure_auth_timing_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_timing_tool_interleaves_and_stops_on_throttling():
    tool = _timing_tool()
    plan = tool.cases(NURSE)
    assert {body["username"] for _, body in plan.values()} == {NURSE, tool.UNKNOWN_USER}
    order, ticks = [], iter(range(10_000))
    times = tool.measure(lambda path, body: order.append(body["username"]) or 401, plan, 3, clock=lambda: next(ticks))
    assert all(len(v) == 3 for v in times.values()) and order[:4] == [NURSE, tool.UNKNOWN_USER] * 2
    assert len(tool.summary(times)) == 4
    with pytest.raises(RuntimeError, match="429"):
        tool.measure(lambda path, body: 429, plan, 1)
    with pytest.raises(RuntimeError, match="unexpected status 200"):
        tool.measure(lambda path, body: 200, plan, 1)


def test_the_timing_tool_gets_only_refusals_from_the_real_routes(browser):
    from fastapi.testclient import TestClient
    from app.main import app

    tool = _timing_tool()
    send = lambda path, body: TestClient(app).post(path, json=body, headers=CSRF).status_code  # noqa: E731
    times = tool.measure(send, tool.cases(NURSE), 1)  # 2 failures per name: under the throttle
    assert all(len(v) == 1 for v in times.values())
    assert "user" in sign_in(browser(), NURSE).json()  # the real password still works afterwards
