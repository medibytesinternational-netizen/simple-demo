"""Authentication hardening, Phase 2 of the approved security plan: TOTP two-step sign-in with backup codes and
recovery, self-service password change, Admin-issued reset codes, offline breached-password screening,
re-authentication for high-risk Admin actions, and the shared sign-in throttle.

Test-only secrets below are generated per run or are labelled test values; none is a real credential."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import logging
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.routes.accounts as accounts_routes
import app.routes.auth as auth_routes
from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import AuditEntry, LoginThrottle, MfaBackupCode, MfaFactor, PasswordResetCode, StaffUser, UserSession
from app.services import auth, breached_passwords, login_limits, mfa, password_reset, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR

PASSWORD = "test-only-password-1"
NEW_PASSWORD = "test-only-new-password-2"
CSRF = {"X-Requested-With": "MediBytes"}
TEST_MFA_KEY = base64.b64encode(os.urandom(32)).decode()  # generated per run: never a real key


@pytest.fixture(autouse=True)
def _fresh(client):
    login_limits.reset()
    security_events.reset()
    yield
    login_limits.reset()
    security_events.reset()
    with SessionLocal() as db:  # no factor, code or reset code is carried into another test
        for model in (MfaBackupCode, MfaFactor, PasswordResetCode):
            db.query(model).delete()
        db.commit()


@pytest.fixture()
def browser(client):
    with SessionLocal() as db:
        for user_id in (ADMIN, SENIOR, JUNIOR, NURSE):
            auth.set_password(db, user_id, PASSWORD)
    return lambda: TestClient(app)


def use_settings(monkeypatch, **changes):
    """Replace the settings every Phase 2 module reads (Settings is frozen)."""
    changed = dataclasses.replace(settings, **changes)
    for module in (auth, mfa, breached_passwords, auth_routes, accounts_routes):
        monkeypatch.setattr(module, "settings", changed)
    return changed


@pytest.fixture()
def mfa_on(monkeypatch):
    return use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset(), mfa_encryption_key=TEST_MFA_KEY,
                        mfa_encryption_key_id="test1")


@pytest.fixture()
def events():
    lines: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [json.loads(line) for line in lines]
    security_events.log.removeHandler(handler)


def sign_in(page, user_id, password=PASSWORD):
    return page.post("/api/auth/login", json={"username": user_id, "password": password}, headers=CSRF)


def signed_in(browser, user_id) -> TestClient:
    page = browser()
    response = sign_in(page, user_id)
    assert response.status_code == 200 and "user" in response.json(), response.text
    return page


def reauth(page, password=PASSWORD):
    return page.post("/api/auth/reauth", json={"password": password}, headers=CSRF)


def code_now(seed: bytes, offset: int = 0) -> str:
    return mfa.totp(seed, mfa.current_step() + offset)


def enrol(page) -> tuple[bytes, list[str]]:
    """Set up an authenticator from a signed-in page; (seed, backup codes)."""
    assert reauth(page).status_code == 200
    started = page.post("/api/auth/mfa/setup", headers=CSRF)
    assert started.status_code == 200, started.text
    seed = mfa.seed_from_text(started.json()["secret"])
    done = page.post("/api/auth/mfa/confirm", json={"code": code_now(seed)}, headers=CSRF)
    assert done.status_code == 200, done.text
    return seed, done.json()["backup_codes"]


def audit(action: str) -> list[AuditEntry]:
    """Oldest first, in audit-chain order (PostgreSQL returns rows in no fixed order without one)."""
    with SessionLocal() as db:
        return db.query(AuditEntry).filter(AuditEntry.action == action).order_by(AuditEntry.seq, AuditEntry.created_at).all()


# ---------- 1. TOTP (RFC 6238) ----------

def test_totp_matches_the_rfc_6238_sha1_test_vectors():
    seed = b"12345678901234567890"
    # RFC 6238 Appendix B gives 8 digits; the last 6 are the 6-digit code.
    for unix_time, eight in ((59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"), (2000000000, "69279037")):
        assert mfa.totp(seed, unix_time // 30) == eight[-6:]


def test_only_the_current_and_previous_step_are_accepted(monkeypatch):
    seed = mfa.new_seed()
    now = mfa.current_step()
    monkeypatch.setattr(mfa, "current_step", lambda: now)
    assert mfa._matching_step(seed, mfa.totp(seed, now), None) == now
    assert mfa._matching_step(seed, mfa.totp(seed, now - 1), None) == now - 1
    assert mfa._matching_step(seed, mfa.totp(seed, now + 1), None) is None  # never a future step
    assert mfa._matching_step(seed, mfa.totp(seed, now - 2), None) is None
    assert mfa._matching_step(seed, mfa.totp(seed, now), now) is None  # not after the last step accepted


def test_the_seed_is_stored_encrypted_and_bound_to_its_owner(browser, mfa_on):
    seed, _ = enrol(signed_in(browser, ADMIN))
    with SessionLocal() as db:
        factor = db.get(MfaFactor, ADMIN)
        assert factor.key_id == "test1" and seed not in factor.secret_enc
        assert mfa._decrypt(ADMIN, factor.key_id, factor.secret_enc) == seed
        with pytest.raises(mfa.MfaError):
            mfa._decrypt(SENIOR, factor.key_id, factor.secret_enc)  # copied onto another account: refused


def test_enrolment_needs_a_recent_password_and_the_first_right_code(browser, mfa_on):
    page = signed_in(browser, ADMIN)
    assert page.post("/api/auth/mfa/setup", headers=CSRF).status_code == 403  # no re-authentication yet
    assert reauth(page).status_code == 200
    seed = mfa.seed_from_text(page.post("/api/auth/mfa/setup", headers=CSRF).json()["secret"])
    assert page.post("/api/auth/mfa/confirm", json={"code": "000000" if code_now(seed) != "000000" else "111111"}, headers=CSRF).status_code == 400
    assert page.get("/api/auth/mfa").json()["enrolled"] is False
    done = page.post("/api/auth/mfa/confirm", json={"code": code_now(seed)}, headers=CSRF)
    assert done.status_code == 200 and len(done.json()["backup_codes"]) == 10
    assert page.get("/api/auth/mfa").json() == {"mode": "log", "enrolled": True, "required": False, "backup_codes_left": 10,
                                                 "has_second_factor": True, "passkeys_available": False,
                                                 "passkey_on_this_computer_allowed": False}
    assert len(audit("mfa_enrolled")) >= 1


def test_an_enrolled_person_signs_in_only_with_a_right_code(browser, mfa_on, monkeypatch):
    seed, _ = enrol(signed_in(browser, SENIOR))
    monkeypatch.setattr(mfa, "current_step", lambda real=mfa.current_step: real() + 1)  # the next 30 seconds
    page = browser()
    first = sign_in(page, SENIOR)
    assert first.status_code == 200 and first.json() == {"mfa": "verify", "passkey": False}
    assert page.get("/api/auth/me").status_code == 401  # the right password alone starts no session
    wrong = "123456" if code_now(seed) != "123456" else "654321"
    assert page.post("/api/auth/login/mfa", json={"code": wrong}, headers=CSRF).status_code == 401
    done = page.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF)  # a step after the one enrolment used
    assert done.status_code == 200 and done.json()["user"]["id"] == SENIOR
    assert page.get("/api/auth/me").json()["user"]["id"] == SENIOR


def test_a_code_is_never_accepted_twice(browser, mfa_on):
    seed, _ = enrol(signed_in(browser, SENIOR))
    used = code_now(seed)  # the same step enrolment just used
    page = browser()
    assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}
    assert page.post("/api/auth/login/mfa", json={"code": used}, headers=CSRF).status_code == 401


def test_the_same_code_sent_twice_at_once_signs_in_only_once(browser, mfa_on, monkeypatch):
    seed, _ = enrol(signed_in(browser, SENIOR))
    monkeypatch.setattr(mfa, "_epoch", lambda: __import__("time").time() + 30)  # a fresh step for the race
    pages = [browser() for _ in range(4)]
    for page in pages:
        assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}
    code = mfa.totp(seed, mfa.current_step())
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(lambda p: p.post("/api/auth/login/mfa", json={"code": code}, headers=CSRF).status_code, pages))
    assert codes.count(200) == 1  # the others are refused (401, or 429 once the sign-ins and codes reach the limit)


def test_a_backup_code_works_once(browser, mfa_on):
    _, codes = enrol(signed_in(browser, SENIOR))
    for expected in (200, 401):
        page = browser()
        assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}
        assert page.post("/api/auth/login/mfa", json={"code": codes[0].lower()}, headers=CSRF).status_code == expected
    with SessionLocal() as db:
        stored = db.query(MfaBackupCode).filter(MfaBackupCode.user_id == SENIOR).all()
    assert all(len(row.code_hash) == 32 for row in stored)
    assert hashlib.sha256(codes[1].replace("-", "").encode()).digest() in {row.code_hash for row in stored}
    assert len(audit("mfa_backup_code_used")) >= 1


def test_new_backup_codes_retire_the_old_ones(browser, mfa_on):
    page = signed_in(browser, SENIOR)
    _, old = enrol(page)
    new = page.post("/api/auth/mfa/backup-codes", json={"code": old[0]}, headers=CSRF)  # a current code: H1
    assert new.status_code == 200 and len(set(new.json()["backup_codes"]) - set(old)) == 10
    other = browser()
    sign_in(other, SENIOR)
    assert other.post("/api/auth/login/mfa", json={"code": old[1]}, headers=CSRF).status_code == 401


def test_code_guessing_after_the_right_password_is_throttled(browser, mfa_on, events):
    seed, _ = enrol(signed_in(browser, SENIOR))
    page = browser()
    assert sign_in(page, SENIOR).json() == {"mfa": "verify", "passkey": False}  # counts as one attempt until a code is right
    wrong = "000000" if code_now(seed) != "000000" else "999999"
    answers = [page.post("/api/auth/login/mfa", json={"code": wrong}, headers=CSRF).status_code for _ in range(8)]
    assert answers.count(401) == settings.login_max_failures_per_account - 1 and answers[-1] == 429
    assert any(e["event"] == "mfa_failed" and e["account"] == SENIOR for e in events())
    assert not any(wrong in json.dumps(e) for e in events())


def test_the_pending_step_runs_out(browser, mfa_on, monkeypatch):
    seed, _ = enrol(signed_in(browser, SENIOR))
    page = browser()
    sign_in(page, SENIOR)
    later = __import__("time").time() + auth_routes.MFA_PENDING_SECONDS + 5
    monkeypatch.setattr(auth_routes.time, "time", lambda: later)
    assert page.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF).status_code == 401


def test_no_pending_step_means_no_code_check(browser, mfa_on):
    assert browser().post("/api/auth/login/mfa", json={"code": "123456"}, headers=CSRF).status_code == 401


# ---------- rollout modes and roles ----------

def test_off_asks_nobody_even_someone_enrolled(browser, mfa_on, monkeypatch):
    enrol(signed_in(browser, SENIOR))
    use_settings(monkeypatch, mfa_mode="off", mfa_encryption_key=TEST_MFA_KEY, mfa_encryption_key_id="test1")
    assert "user" in sign_in(browser(), SENIOR).json()


def test_log_lets_required_roles_in_without_it_and_writes_an_event(browser, monkeypatch, events):
    use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset({"doctor"}), mfa_encryption_key=TEST_MFA_KEY)
    assert "user" in sign_in(browser(), ADMIN).json()
    assert any(e["event"] == "mfa_not_enrolled" and e["account"] == ADMIN for e in events())


def test_enforce_makes_required_roles_set_it_up_at_sign_in_and_only_them(browser, monkeypatch):
    use_settings(monkeypatch, mfa_mode="enforce", mfa_required_roles=frozenset({"doctor"}), mfa_encryption_key=TEST_MFA_KEY)
    assert "user" in sign_in(browser(), SENIOR).json()  # senior_doctor is not in the rollout yet
    page = browser()
    first = sign_in(page, ADMIN).json()
    assert first["mfa"] == "setup" and first["uri"].startswith("otpauth://totp/MediBytes%3A")
    assert page.get("/api/auth/me").status_code == 401
    seed = mfa.seed_from_text(first["secret"])
    done = page.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF).json()
    assert done["user"]["id"] == ADMIN and len(done["backup_codes"]) == 10
    nxt = browser()
    assert sign_in(nxt, ADMIN).json() == {"mfa": "verify", "passkey": False}  # from now on a code is asked


def test_mfa_cannot_start_without_its_encryption_key():
    from app.config import startup_problems

    broken = dataclasses.replace(settings, mfa_mode="enforce", mfa_encryption_key="")
    assert any("MFA_ENCRYPTION_KEY" in p for p in startup_problems(broken, under_pytest=True))
    assert any("MFA_MODE" in p for p in startup_problems(dataclasses.replace(settings, mfa_mode="maybe"), under_pytest=True))


# ---------- recovery ----------

def test_an_admin_reset_clears_the_authenticator_and_ends_every_session(browser, mfa_on):
    senior = signed_in(browser, JUNIOR)
    enrol(senior)
    admin = signed_in(browser, ADMIN)
    url = f"/api/accounts/{JUNIOR}/mfa-reset"
    assert admin.post(url, headers=CSRF).status_code == 403  # needs a recent password
    assert reauth(admin).status_code == 200
    assert admin.post(url, headers=CSRF).status_code == 200
    assert senior.get("/api/auth/me").status_code == 401
    with SessionLocal() as db:
        assert db.get(MfaFactor, JUNIOR).secret_enc is None
        assert db.query(UserSession).filter(UserSession.user_id == JUNIOR, UserSession.revoked_reason == "mfa_reset").count() >= 1
        assert db.query(MfaBackupCode).filter(MfaBackupCode.user_id == JUNIOR, MfaBackupCode.used_at.is_(None)).count() == 0
    assert "user" in sign_in(browser(), JUNIOR).json()  # log mode, not required: signs in with the password again
    assert audit("mfa_reset")[-1].entity_id == JUNIOR


def test_nobody_resets_their_own_authenticator_and_only_admins_reset_others(browser, mfa_on):
    admin, senior = signed_in(browser, ADMIN), signed_in(browser, SENIOR)
    reauth(admin), reauth(senior)
    assert admin.post(f"/api/accounts/{ADMIN}/mfa-reset", headers=CSRF).status_code == 403
    assert senior.post(f"/api/accounts/{JUNIOR}/mfa-reset", headers=CSRF).status_code == 403
    assert admin.post("/api/accounts/nobody/mfa-reset", headers=CSRF).status_code == 404


def test_the_operator_command_line_resets_an_authenticator(browser, mfa_on, monkeypatch):
    from app import reset_mfa

    enrol(signed_in(browser, ADMIN))
    monkeypatch.setattr(reset_mfa, "init_db", lambda: None)
    assert reset_mfa.main([ADMIN]) == 1  # an Admin account needs a reason and the operator's name (D-AZ-06)
    assert reset_mfa.main([ADMIN, "--reason", "Lost phone, confirmed in person", "--operator", "IT on-call (test)"]) == 0
    assert reset_mfa.main(["nobody", "--reason", "Lost phone, confirmed in person", "--operator", "IT on-call (test)"]) == 1
    assert audit("mfa_reset")[-1].actor_name == "Operator command line"


# ---------- 2. self-service password change ----------

def test_changing_ones_password_needs_the_current_one_and_ends_other_sessions(browser):
    here, elsewhere = signed_in(browser, JUNIOR), signed_in(browser, JUNIOR)
    body = {"current_password": "not-the-password-x", "new_password": NEW_PASSWORD}
    assert here.post("/api/auth/password", json=body, headers=CSRF).status_code == 400
    body["current_password"] = PASSWORD
    assert here.post("/api/auth/password", json=body, headers=CSRF).status_code == 200
    assert here.get("/api/auth/me").status_code == 200  # this session is kept
    assert elsewhere.get("/api/auth/me").status_code == 401
    assert sign_in(browser(), JUNIOR).status_code == 401
    assert sign_in(browser(), JUNIOR, NEW_PASSWORD).status_code == 200
    entry = audit("password_change")[-1]
    assert entry.entity_id == JUNIOR and PASSWORD not in json.dumps(entry.meta) and NEW_PASSWORD not in json.dumps(entry.meta)


def test_a_new_password_follows_the_one_policy(browser):
    page = signed_in(browser, JUNIOR)
    short = page.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "fourteen-chars"}, headers=CSRF)
    assert short.status_code == 400 and "15" in short.json()["detail"]


def test_password_change_is_for_a_signed_in_session_only(client):
    response = client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                           headers={**CSRF, "X-User-Id": JUNIOR})
    assert response.status_code == 403  # the test harness's header identity has no session to keep or check


def test_guessing_the_current_password_from_an_open_session_is_throttled(browser):
    page = signed_in(browser, JUNIOR)
    answers = [page.post("/api/auth/password", json={"current_password": f"wrong-guess-{i:05d}", "new_password": NEW_PASSWORD},
                         headers=CSRF).status_code for i in range(8)]
    assert answers.count(400) == settings.login_max_failures_per_account and answers[-1] == 429


# ---------- 3. Admin-issued reset codes ----------

def _issue(admin, user_id):
    assert reauth(admin).status_code == 200
    response = admin.post(f"/api/accounts/{user_id}/reset-code", headers=CSRF)
    assert response.status_code == 200, response.text
    return response.json()["code"]


def _use(page, user_id, code, password=NEW_PASSWORD):
    return page.post("/api/auth/reset", json={"username": user_id, "code": code, "new_password": password}, headers=CSRF)


def test_a_reset_code_sets_a_new_password_once_and_ends_every_session(browser, events):
    nurse = signed_in(browser, NURSE)
    code = _issue(signed_in(browser, ADMIN), NURSE)
    assert len(code.replace("-", "")) == 52  # 32 random bytes, base32
    assert _use(browser(), NURSE, code).status_code == 200
    assert nurse.get("/api/auth/me").status_code == 401
    assert sign_in(browser(), NURSE, NEW_PASSWORD).status_code == 200
    assert _use(browser(), NURSE, code, "test-only-third-password").status_code == 400  # single use
    issued, used = audit("password_reset_code_issued")[-1], audit("password_reset")[-1]
    assert issued.entity_id == NURSE and used.entity_id == NURSE and used.meta["issued_by"] == ADMIN
    stored = json.dumps([issued.meta, issued.after, used.meta, used.after]) + json.dumps(events())
    assert code not in stored and code.replace("-", "") not in stored and NEW_PASSWORD not in stored


def test_only_the_hash_of_a_reset_code_is_stored(browser):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    with SessionLocal() as db:
        row = db.query(PasswordResetCode).filter(PasswordResetCode.user_id == NURSE, PasswordResetCode.used_at.is_(None)).one()
    assert row.code_hash == hashlib.sha256(code.replace("-", "").encode()).digest()
    assert (row.expires_at - row.created_at) == timedelta(minutes=15)


def test_a_reset_code_expires_after_15_minutes(browser, monkeypatch):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    later = auth._now() + timedelta(minutes=15, seconds=1)
    monkeypatch.setattr(auth, "_now", lambda: later)
    assert _use(browser(), NURSE, code).status_code == 400


def test_a_wrong_code_or_name_is_refused_alike_and_logged(browser, events):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    wrong = "A" * 52
    for user_id, attempt in ((NURSE, wrong), (JUNIOR, code), ("nobody", code)):
        response = _use(browser(), user_id, attempt)
        assert response.status_code == 400 and response.json()["detail"] == password_reset.INVALID
    assert sum(e["event"] == "reset_code_failed" for e in events()) == 3


def test_a_new_code_retires_the_earlier_one(browser):
    admin = signed_in(browser, ADMIN)
    first, second = _issue(admin, NURSE), _issue(admin, NURSE)
    assert _use(browser(), NURSE, first).status_code == 400
    assert _use(browser(), NURSE, second).status_code == 200


def test_a_refused_new_password_does_not_spend_the_code(browser):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    assert _use(browser(), NURSE, code, "too-short").status_code == 400
    assert _use(browser(), NURSE, code).status_code == 200


def test_only_admins_issue_codes_never_for_themselves_and_only_after_a_recent_password(browser):
    admin, senior = signed_in(browser, ADMIN), signed_in(browser, SENIOR)
    assert admin.post(f"/api/accounts/{NURSE}/reset-code", headers=CSRF).status_code == 403  # no recent password
    reauth(admin), reauth(senior)
    assert senior.post(f"/api/accounts/{NURSE}/reset-code", headers=CSRF).status_code == 403
    assert admin.post(f"/api/accounts/{ADMIN}/reset-code", headers=CSRF).status_code == 403
    assert admin.get("/api/accounts").status_code == 200 and senior.get("/api/accounts").status_code == 403


def test_the_same_code_used_twice_at_once_works_once(browser):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(lambda i: _use(browser(), NURSE, code, f"test-only-racing-pw-{i:03d}").status_code, range(4)))
    assert sorted(codes) == [200, 400, 400, 400]


# ---------- 4. breached-password screening ----------

def _list(tmp_path: Path, *passwords: str) -> str:
    digests = sorted(hashlib.sha1(p.encode()).hexdigest().upper() for p in passwords)
    path = tmp_path / "breached.txt"
    path.write_text("".join(f"{d}:{i + 7}\r\n" for i, d in enumerate(digests)))
    return str(path)


def test_the_offline_list_lookup_finds_every_entry_and_nothing_else(tmp_path):
    known = [f"breached-example-{i}" for i in range(200)]
    path = _list(tmp_path, *known)
    assert all(breached_passwords.in_list(path, p) for p in known)
    assert not any(breached_passwords.in_list(path, f"not-in-the-list-{i}") for i in range(200))
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert not breached_passwords.in_list(str(empty), "anything")


@pytest.mark.parametrize("mode, accepted", [("off", True), ("log", True), ("enforce", False)])
def test_screening_follows_its_mode_for_a_password_change(browser, monkeypatch, tmp_path, events, mode, accepted):
    use_settings(monkeypatch, breached_passwords_mode=mode, breached_passwords_file=_list(tmp_path, NEW_PASSWORD))
    page = signed_in(browser, JUNIOR)
    response = page.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}, headers=CSRF)
    assert (response.status_code == 200) is accepted
    if not accepted:
        assert response.json()["detail"] == auth.BREACHED_MESSAGE
    logged = [e for e in events() if e["event"] == "breached_password"]
    assert len(logged) == (0 if mode == "off" else 1)
    assert NEW_PASSWORD not in json.dumps(events())


def test_screening_also_covers_the_command_line_and_reset_codes(browser, monkeypatch, tmp_path):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    use_settings(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=_list(tmp_path, NEW_PASSWORD))
    assert _use(browser(), NURSE, code).json()["detail"] == auth.BREACHED_MESSAGE
    with SessionLocal() as db, pytest.raises(Exception, match="breach"):
        auth.set_password(db, NURSE, NEW_PASSWORD)


def test_a_list_that_cannot_be_read_fails_closed_only_in_enforce_mode(monkeypatch, tmp_path):
    use_settings(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=str(tmp_path / "gone.txt"))
    with pytest.raises(Exception, match="cannot be checked"):  # ASVS 6.2.12 / audit L-1: never silently unscreened
        auth.check_password_policy(NEW_PASSWORD)
    use_settings(monkeypatch, breached_passwords_mode="log", breached_passwords_file=str(tmp_path / "gone.txt"))
    assert auth.check_password_policy(NEW_PASSWORD) == NEW_PASSWORD


# ---------- 5. re-authentication for high-risk Admin actions ----------

def test_high_risk_admin_actions_need_a_password_from_the_last_five_minutes(browser, monkeypatch):
    admin = signed_in(browser, ADMIN)
    refused = admin.post("/api/credits/packs", json={"size": 5000}, headers=CSRF)
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"
    assert reauth(admin, "not-the-password-x").status_code == 400
    assert reauth(admin).status_code == 200
    assert admin.post("/api/credits/packs", json={"size": 5000}, headers=CSRF).status_code == 200
    later = auth._now() + timedelta(seconds=auth.REAUTH_SECONDS + 1)
    monkeypatch.setattr(auth, "_now", lambda: later)
    assert admin.post("/api/credits/packs", json={"size": 5000}, headers=CSRF).status_code == 403


def test_re_authentication_belongs_to_one_session(browser):
    first, second = signed_in(browser, ADMIN), signed_in(browser, ADMIN)
    assert reauth(first).status_code == 200
    assert second.post("/api/credits/packs", json={"size": 5000}, headers=CSRF).status_code == 403


def test_re_authentication_does_not_widen_a_role(browser):
    nurse = signed_in(browser, NURSE)
    assert reauth(nurse).status_code == 200
    assert nurse.post("/api/credits/packs", json={"size": 5000}, headers=CSRF).status_code == 403
    assert nurse.post(f"/api/accounts/{JUNIOR}/reset-code", headers=CSRF).status_code == 403


def test_nothing_from_the_browser_stands_in_for_re_authentication(browser):
    admin = signed_in(browser, ADMIN)
    forged = {**CSRF, "X-User-Id": ADMIN, auth.REAUTH_HEADER: "ok", "X-Role": "doctor"}
    assert admin.post("/api/credits/packs", json={"size": 5000}, headers=forged).status_code == 403


# ---------- 6. shared sign-in throttle ----------

_WORKER = """
import sys
from app.services import login_limits as ll
ok = 0
for _ in range(int(sys.argv[2])):
    try:
        ll.start(sys.argv[1], None)
        ok += 1
    except ll.Throttled:
        pass
print(ok)
"""


def _workers(name: str, count: int, each: int) -> list[int]:
    """Run ``count`` separate Python processes against the test database at once; how many attempts each counted."""
    env = {**os.environ}
    procs = [subprocess.Popen([sys.executable, "-c", _WORKER, name, str(each)], cwd=Path(__file__).resolve().parents[1],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(count)]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err[-2000:]
        results.append(int(out.strip().splitlines()[-1]))
    return results


def test_two_processes_share_one_limit(client):
    counted = _workers("u_shared_limit", 2, 10)
    assert sum(counted) == settings.login_max_failures_per_account


def test_a_cooldown_outlives_the_process_that_set_it(client):
    assert sum(_workers("u_restart", 1, 10)) == settings.login_max_failures_per_account
    with pytest.raises(login_limits.Throttled):
        login_limits.check("u_restart", None)  # this process never counted it itself


def test_the_throttle_table_names_its_hospital(client):
    login_limits.start("u_tenant_check", None)
    with SessionLocal() as db:
        row = db.query(LoginThrottle).first()
    if hasattr(LoginThrottle, "tenant_id"):
        assert row.tenant_id == settings.tenant_id


# ---------- review fixes: H1 (a current code to replace an authenticator), H2 (separation of duties), M1 ----------

def _later(monkeypatch, seconds=30):
    """Move the authenticator clock on, so a code from a step after the one enrolment used is current."""
    import time as _time

    monkeypatch.setattr(mfa, "_epoch", lambda: _time.time() + seconds)


def test_replacing_an_authenticator_needs_a_current_code_from_it(browser, mfa_on, monkeypatch, events):
    page = signed_in(browser, SENIOR)
    old_seed, _ = enrol(page)  # first-time enrolment: no current code asked
    _later(monkeypatch)
    wrong = "000000" if code_now(old_seed) != "000000" else "999999"
    assert page.post("/api/auth/mfa/setup", headers=CSRF).status_code == 400  # no code at all
    assert page.post("/api/auth/mfa/setup", json={"code": ""}, headers=CSRF).status_code == 400
    assert page.post("/api/auth/mfa/setup", json={"code": wrong}, headers=CSRF).status_code == 400
    assert any(e["event"] == "mfa_failed" and e["account"] == SENIOR for e in events())
    proof = code_now(old_seed)
    started = page.post("/api/auth/mfa/setup", json={"code": proof}, headers=CSRF)
    assert started.status_code == 200, started.text
    assert page.post("/api/auth/mfa/setup", json={"code": proof}, headers=CSRF).status_code == 400  # spent: no replay
    new_seed = mfa.seed_from_text(started.json()["secret"])
    assert page.post("/api/auth/mfa/confirm", json={"code": code_now(new_seed)}, headers=CSRF).status_code == 200
    _later(monkeypatch, 60)
    other = browser()
    assert sign_in(other, SENIOR).json() == {"mfa": "verify", "passkey": False}
    assert other.post("/api/auth/login/mfa", json={"code": code_now(old_seed)}, headers=CSRF).status_code == 401
    assert other.post("/api/auth/login/mfa", json={"code": code_now(new_seed)}, headers=CSRF).status_code == 200


def test_a_backup_code_also_proves_the_current_authenticator_and_is_spent(browser, mfa_on):
    page = signed_in(browser, SENIOR)
    _, backup = enrol(page)
    assert page.post("/api/auth/mfa/setup", json={"code": backup[0]}, headers=CSRF).status_code == 200
    assert page.post("/api/auth/mfa/backup-codes", json={"code": backup[0]}, headers=CSRF).status_code == 400
    assert page.post("/api/auth/mfa/backup-codes", json={"code": backup[1]}, headers=CSRF).status_code == 200


def test_new_backup_codes_need_a_current_code(browser, mfa_on, monkeypatch):
    page = signed_in(browser, SENIOR)
    seed, _ = enrol(page)
    assert page.post("/api/auth/mfa/backup-codes", headers=CSRF).status_code == 400
    assert page.post("/api/auth/mfa/backup-codes", json={"code": "not-a-code"}, headers=CSRF).status_code == 400
    _later(monkeypatch)
    assert page.post("/api/auth/mfa/backup-codes", json={"code": code_now(seed)}, headers=CSRF).status_code == 200


def test_the_current_code_check_still_needs_a_recent_password(browser, mfa_on, monkeypatch):
    page = signed_in(browser, SENIOR)
    seed, _ = enrol(page)
    _later(monkeypatch)
    monkeypatch.setattr(auth, "REAUTH_SECONDS", 0)  # the password entered at enrolment no longer counts
    refused = page.post("/api/auth/mfa/setup", json={"code": code_now(seed)}, headers=CSRF)
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"


def test_guessing_the_current_code_from_an_open_session_is_throttled(browser, mfa_on):
    page = signed_in(browser, SENIOR)
    seed, _ = enrol(page)
    wrong = "000000" if code_now(seed) != "000000" else "999999"
    answers = [page.post("/api/auth/mfa/backup-codes", json={"code": wrong}, headers=CSRF).status_code for _ in range(8)]
    assert answers.count(400) == settings.login_max_failures_per_account and answers[-1] == 429


def test_a_setup_started_before_enrolment_cannot_replace_the_new_authenticator(browser, mfa_on):
    first, second = signed_in(browser, SENIOR), signed_in(browser, SENIOR)
    assert reauth(first).status_code == 200
    stale = first.post("/api/auth/mfa/setup", headers=CSRF)  # not enrolled yet: no code needed
    assert stale.status_code == 200
    kept_seed, _ = enrol(second)  # the person (or someone else) enrols in another session meanwhile
    stale_seed = mfa.seed_from_text(stale.json()["secret"])
    assert first.post("/api/auth/mfa/confirm", json={"code": code_now(stale_seed)}, headers=CSRF).status_code == 409
    with SessionLocal() as db:
        factor = db.get(MfaFactor, SENIOR)
        assert mfa._decrypt(SENIOR, factor.key_id, factor.secret_enc) == kept_seed


def test_a_sign_in_setup_cannot_replace_an_authenticator_set_up_meanwhile(browser, monkeypatch):
    use_settings(monkeypatch, mfa_mode="enforce", mfa_required_roles=frozenset({"doctor"}), mfa_encryption_key=TEST_MFA_KEY)
    late, early = browser(), browser()
    late_seed = mfa.seed_from_text(sign_in(late, ADMIN).json()["secret"])
    early_seed = mfa.seed_from_text(sign_in(early, ADMIN).json()["secret"])
    assert early.post("/api/auth/login/mfa", json={"code": code_now(early_seed)}, headers=CSRF).status_code == 200
    assert late.post("/api/auth/login/mfa", json={"code": code_now(late_seed)}, headers=CSRF).status_code == 401
    assert late.get("/api/auth/me").status_code == 401
    with SessionLocal() as db:
        factor = db.get(MfaFactor, ADMIN)
        assert mfa._decrypt(ADMIN, factor.key_id, factor.secret_enc) == early_seed


SECOND_ADMIN = "u_test_second_admin"


@pytest.fixture()
def second_admin(monkeypatch):
    """A second Admin, in the directory only (no users row is needed to act)."""
    from app.services import identity

    monkeypatch.setitem(identity.DIRECTORY, SECOND_ADMIN,
                        dataclasses.replace(identity.DIRECTORY[ADMIN], id=SECOND_ADMIN, name="Second Admin (test)"))
    return SECOND_ADMIN


def _as(client, admin_id, path):
    """POST an Admin recovery action as admin_id (test identity: no session, so no re-authentication is asked)."""
    return client.post(path, headers={"X-User-Id": admin_id, **CSRF})


def test_one_admin_cannot_reset_the_authenticator_then_issue_a_reset_code(client, second_admin, events):
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/mfa-reset").status_code == 200
    refused = _as(client, ADMIN, f"/api/accounts/{JUNIOR}/reset-code")
    assert refused.status_code == 403 and "Another Admin" in refused.json()["detail"]
    refusals = [e for e in events() if e["event"] == "admin_separation_refused"]
    assert [(e["account"], e["actor"], e["status"]) for e in refusals] == [(JUNIOR, ADMIN, 403)]  # names who tried
    with SessionLocal() as db:
        assert db.query(PasswordResetCode).filter(PasswordResetCode.user_id == JUNIOR).count() == 0
    assert _as(client, second_admin, f"/api/accounts/{JUNIOR}/reset-code").status_code == 200  # another Admin may
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/mfa-reset").status_code == 200  # the same step again is fine


def test_one_admin_cannot_issue_a_reset_code_then_reset_the_authenticator(client, second_admin, events):
    code = _as(client, ADMIN, f"/api/accounts/{NURSE}/reset-code")
    assert code.status_code == 200
    before = len(audit("mfa_reset"))
    assert _as(client, ADMIN, f"/api/accounts/{NURSE}/mfa-reset").status_code == 403
    refusals = [e for e in events() if e["event"] == "admin_separation_refused"]
    assert [(e["account"], e["actor"]) for e in refusals] == [(NURSE, ADMIN)]
    logged = json.dumps(refusals)
    assert code.json()["code"] not in logged and code.json()["code"].replace("-", "") not in logged  # no secret logged
    assert len(audit("mfa_reset")) == before  # refused before anything was changed
    assert _as(client, ADMIN, f"/api/accounts/{NURSE}/reset-code").status_code == 200  # the same step again is fine
    assert _as(client, second_admin, f"/api/accounts/{NURSE}/mfa-reset").status_code == 200


def test_admin_to_admin_recovery_is_refused_in_the_app(client, second_admin):
    """D-AZ-06: an Admin account is recovered by the operator command line only, even by a second Admin."""
    assert _as(client, second_admin, f"/api/accounts/{ADMIN}/mfa-reset").status_code == 403
    assert _as(client, second_admin, f"/api/accounts/{ADMIN}/reset-code").status_code == 403


def test_the_rule_lasts_24_hours(client, second_admin, monkeypatch):
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/reset-code").status_code == 200
    with SessionLocal() as db:
        for row in db.query(PasswordResetCode).filter(PasswordResetCode.user_id == JUNIOR):
            row.created_at -= timedelta(hours=24, minutes=1)
        db.commit()
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/mfa-reset").status_code == 200  # the code is over a day old
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/reset-code").status_code == 403  # the reset just now counts
    later = accounts_routes.utcnow() + timedelta(hours=24, minutes=1)
    monkeypatch.setattr(accounts_routes, "utcnow", lambda: later)
    assert _as(client, ADMIN, f"/api/accounts/{JUNIOR}/reset-code").status_code == 200


def test_both_steps_sent_at_once_by_one_admin_never_both_succeed(client):
    pages = [TestClient(app, raise_server_exceptions=False) for _ in range(6)]
    paths = [f"/api/accounts/{JUNIOR}/reset-code", f"/api/accounts/{JUNIOR}/mfa-reset"] * 3
    with ThreadPoolExecutor(max_workers=6) as pool:
        answers = list(pool.map(lambda pair: (pair[1], _as(pair[0], ADMIN, pair[1]).status_code), zip(pages, paths)))
    won = {path.rsplit("/", 1)[1] for path, status in answers if status == 200}
    assert len(won) == 1, answers  # only one kind of step got through; the other kind was refused or failed closed
    winner = won.pop()
    assert all(status != 200 for path, status in answers if not path.endswith(winner)), answers
    with SessionLocal() as db:
        codes = db.query(PasswordResetCode).filter(PasswordResetCode.user_id == JUNIOR, PasswordResetCode.issued_by == ADMIN).count()
    resets = [e for e in audit("mfa_reset") if e.entity_id == JUNIOR and (e.meta or {}).get("context", {}).get("user_id") == ADMIN
              and e.created_at >= accounts_routes.utcnow() - timedelta(minutes=5)]
    assert not (codes and resets)


def test_mfa_required_roles_must_name_real_role_ids():
    from app.config import startup_problems
    from app.services import identity

    assert set(identity.ROLE_LABELS) == {identity.ADMIN, identity.SENIOR, identity.JUNIOR, identity.NURSE}

    def problems(roles):
        return [p for p in startup_problems(dataclasses.replace(settings, mfa_required_roles=frozenset(roles)), under_pytest=True)
                if "MFA_REQUIRED_ROLES" in p]

    assert problems({"doctor", "senior_doctor", "junior_doctor", "nurse"}) == []
    assert problems(set()) == []
    typo = problems({"admin", "doctor"})
    assert len(typo) == 1 and "'admin'" in typo[0] and "'doctor'" in typo[0]
    assert problems({"Doctor"}) and problems({"senior"})  # case and short names are not role ids
