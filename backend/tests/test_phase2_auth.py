"""Phase 2 of the database plan: staff sign in with a password, and the acting user comes from the
signed session cookie, never from a header the browser can set.

Each test uses its own ``TestClient`` as a browser: it keeps cookies and sends no X-User-Id.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import httpx
import itsdangerous
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import main as _main_module
from app.config import Settings, settings, startup_problems
from app.db import SessionLocal
from app.main import app
from app.models import StaffUser, UserSession
from app.services import auth, identity, login_limits

from .helpers import ADMIN, ASTHMA, JUNIOR, NURSE, PRODUCTION_SECURITY, PRODUCTION_SECURITY_ENV, SENIOR, SYSTEM, owner_session

# Test-only passwords. Never use a real password in test code.
PASSWORD = "test-only-password-1"
CSRF = {"X-Requested-With": "MediBytes"}


@pytest.fixture(autouse=True)
def _fresh_sign_in_limits():
    """Every test starts and ends with no sign-in failures counted."""
    login_limits.reset()
    yield
    login_limits.reset()


@pytest.fixture()
def browser(client):
    """A new browser (no cookies, no X-User-Id), with test passwords set for the clinical staff and Admin."""
    with SessionLocal() as db:
        for user_id in (ADMIN, SENIOR, JUNIOR, NURSE):
            auth.set_password(db, user_id, PASSWORD)

    def new_browser():
        page = TestClient(app)
        if identity.clinical_mode():
            page.headers["X-Patient-Id"] = identity.DEFAULT_PATIENT_ID  # no default patient in clinical mode (AZ-12)
        return page

    return new_browser


def sign_in(browser, user_id: str, password: str = PASSWORD):
    return browser.post("/api/auth/login", json={"username": user_id, "password": password}, headers=CSRF)


def signed_in(make, user_id: str) -> TestClient:
    page = make()
    assert sign_in(page, user_id).status_code == 200
    return page


# ---------- sign in ----------

def test_the_right_password_signs_in_and_sets_an_httponly_strict_cookie(browser):
    page = browser()
    response = sign_in(page, SENIOR)
    assert response.status_code == 200, response.text
    assert response.json()["user"]["id"] == SENIOR
    cookie = next(h for h in response.headers.get_list("set-cookie") if h.startswith("mb_session=")).lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert PASSWORD.lower() not in cookie
    assert page.get("/api/auth/me").json()["user"]["id"] == SENIOR
    assert page.get("/api/meta").json()["user"]["id"] == SENIOR


def test_sign_in_also_accepts_the_staff_email_in_any_case(browser):
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).email = "nurse.test@example.invalid"
        db.commit()
    try:
        page = browser()
        response = page.post("/api/auth/login", json={"username": "Nurse.Test@Example.INVALID", "password": PASSWORD}, headers=CSRF)
        assert response.status_code == 200, response.text
        assert response.json()["user"]["id"] == NURSE
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, NURSE).email = None
            db.commit()


@pytest.mark.parametrize("username, password", [
    (SENIOR, "wrong-password-123"),
    (SENIOR, ""),
    ("u_nobody", PASSWORD),
    ("", PASSWORD),
    ("sys_hms", PASSWORD),  # the system link is not a person and cannot sign in
])
def test_a_wrong_password_or_unknown_name_is_refused_with_one_message(browser, username, password):
    page = browser()
    response = page.post("/api/auth/login", json={"username": username, "password": password}, headers=CSRF)
    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect user name or password"
    assert "set-cookie" not in response.headers
    assert page.get("/api/meta").status_code == 401


def test_staff_with_no_password_set_cannot_sign_in(browser):
    with SessionLocal() as db:
        row = db.get(StaffUser, JUNIOR)
        if row is not None:
            row.password_hash = None
            db.commit()
    assert sign_in(browser(), JUNIOR).status_code == 401


def test_a_deactivated_account_cannot_sign_in(browser):
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).is_active = False
        db.commit()
    try:
        assert sign_in(browser(), NURSE).status_code == 401
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, NURSE).is_active = True
            db.commit()
        identity.load_database_users()  # clinical mode: the directory follows the users table (AZ-17)


def test_passwords_are_stored_as_argon2id_with_the_owasp_setting(browser):
    with SessionLocal() as db:
        stored = db.get(StaffUser, SENIOR).password_hash
    assert stored.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert PASSWORD not in stored


def test_a_short_password_is_refused():
    with pytest.raises(ValueError):
        auth.hash_password("short")


# ---------- no session, no access; no impersonation ----------

@pytest.mark.parametrize("path", ["/api/meta", "/api/patients", "/api/users", "/api/audit", "/api/auth/me"])
def test_a_browser_that_has_not_signed_in_is_refused(browser, path):
    assert browser().get(path).status_code == 401


@pytest.mark.parametrize("env", ["", "development", "production"])
def test_outside_test_mode_x_user_id_is_ignored(browser, monkeypatch, env):
    monkeypatch.setattr(_main_module, "settings", dataclasses.replace(settings, medibytes_env=env))
    page = browser()
    assert page.get("/api/meta", headers={"X-User-Id": ADMIN}).status_code == 401
    assert page.get("/api/audit", headers={"X-User-Id": ADMIN}).status_code == 401


def test_a_signed_in_user_cannot_act_as_someone_else_with_x_user_id(browser):
    page = signed_in(browser, NURSE)
    assert page.get("/api/auth/me", headers={"X-User-Id": ADMIN}).json()["user"]["id"] == NURSE
    assert page.get("/api/audit", headers={"X-User-Id": ADMIN}).status_code == 403


def test_a_tampered_cookie_is_refused(browser):
    page = signed_in(browser, NURSE)
    value = page.cookies.get("mb_session")
    page.cookies.set("mb_session", value[:-4] + ("AAAA" if not value.endswith("AAAA") else "BBBB"))
    assert page.get("/api/auth/me").status_code == 401


# ---------- expiry and sign out ----------

def test_a_session_expires_after_its_maximum_age(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    assert page.get("/api/auth/me").status_code == 200
    later = auth._now() + timedelta(seconds=settings.session_max_age_seconds + 1)
    # Only the session clock moves: the cookie signature stays valid, so this is the row's absolute limit.
    monkeypatch.setattr(auth, "_now", lambda: later)
    assert page.get("/api/auth/me").status_code == 401
    monkeypatch.undo()
    assert page.get("/api/auth/me").status_code == 401  # the expired cookie was removed


def test_sign_out_ends_the_session(browser):
    page = signed_in(browser, SENIOR)
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert page.get("/api/auth/me").status_code == 401
    assert page.get("/api/meta").status_code == 401


@pytest.mark.skipif(settings.clinical_pg_schema, reason="clinical mode: the directory follows the users table (AZ-17), "
                    "so removal is deactivation; see test_deactivating_a_user_ends_their_sessions_at_once_and_for_good")
def test_a_user_removed_after_sign_in_loses_access(browser, monkeypatch):
    page = signed_in(browser, NURSE)
    monkeypatch.delitem(identity.DIRECTORY, NURSE)
    assert page.get("/api/auth/me").status_code == 401


# ---------- tenant ----------

def test_a_session_from_another_hospital_is_refused(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    monkeypatch.setattr(auth, "settings", dataclasses.replace(settings, tenant_id="other_hospital"))
    assert page.get("/api/auth/me").status_code == 401


def test_the_session_records_the_hospital_it_was_signed_in_for(browser):
    session: dict = {}
    with SessionLocal() as db:
        auth.start_session(db, session, identity.DIRECTORY[SENIOR], method="password")
        assert session["tenant_id"] == settings.tenant_id
        assert auth.session_user_id(db, session) == SENIOR
        assert auth.session_user_id(db, {**session, "tenant_id": "other_hospital"}) is None


# ---------- CSRF ----------

def test_writes_with_the_cookie_need_the_custom_header(browser):
    page = signed_in(browser, ADMIN)
    assert page.post("/api/auth/reauth", json={"password": PASSWORD}, headers=CSRF).status_code == 200  # Phase 2 high-risk action
    assert page.post("/api/demo/reset?mode=start").status_code == 403
    assert page.post("/api/demo/reset?mode=start", headers=CSRF).status_code == 200
    assert page.get("/api/meta").status_code == 200  # reads need no header


def test_sign_in_itself_needs_the_custom_header(browser):
    response = browser().post("/api/auth/login", json={"username": SENIOR, "password": PASSWORD})
    assert response.status_code == 403


# ---------- roles and signing through a real session ----------

def test_each_role_keeps_its_permissions_when_signed_in(browser):
    admin, senior, nurse = (signed_in(browser, staff) for staff in (ADMIN, SENIOR, NURSE))
    assert admin.get("/api/audit").status_code == 200
    assert senior.get("/api/audit").status_code == 403
    assert nurse.get("/api/audit").status_code == 403
    assert nurse.post("/api/demo/reset?mode=start", headers=CSRF).status_code == 403
    assert "approve_draft" in senior.get("/api/auth/me").json()["allowed_actions"]
    assert "approve_draft" not in admin.get("/api/auth/me").json()["allowed_actions"]


def test_the_signer_is_the_signed_in_doctor_not_the_name_in_the_body(browser):
    page = signed_in(browser, SENIOR)
    page.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "test"}, headers=CSRF)
    draft = page.post("/api/notes/generate", json={"feature": "F1", "transcript": ASTHMA}, headers=CSRF).json()["draft"]
    response = page.post(
        f"/api/drafts/{draft['id']}/approve",
        json={"approved_by": "Dr. Someone Else", "approved_at": "2000-01-01T00:00:00"},
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    assert response.json()["event"]["approved_by"] == "Dr. Arjun Rao"
    assert not response.json()["event"]["approved_at"].startswith("2000")


def test_a_signed_in_nurse_cannot_sign(browser, client):
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "test"})
    draft = client.post("/api/notes/generate", json={"feature": "F1", "transcript": ASTHMA}).json()["draft"]
    nurse = signed_in(browser, NURSE)
    assert nurse.post(f"/api/drafts/{draft['id']}/approve", json={"approved_by": "Dr. Arjun Rao"}, headers=CSRF).status_code == 403


# ---------- the hospital system link (closes the Phase 1 combined-header gap) ----------

def test_a_signed_in_user_cannot_borrow_the_system_link_without_its_secret(browser):
    page = signed_in(browser, SENIOR)
    no_secret = {**CSRF, "X-System-Id": "sys_hms"}
    assert page.post("/api/alerts/evaluate", headers=no_secret).status_code == 403
    assert page.post("/api/integrations/outbox/retry", headers=no_secret).status_code == 403
    assert page.post("/api/alerts/evaluate", headers={**CSRF, **SYSTEM}).status_code == 200


def test_a_named_user_with_the_system_id_but_no_secret_is_refused(client):
    assert client.post("/api/alerts/evaluate", headers={"X-System-Id": "sys_hms"}).status_code == 403
    assert client.post("/api/alerts/evaluate", headers=SYSTEM).status_code == 200


def test_a_wrong_system_secret_is_refused_on_the_route_too(client):
    wrong = {"X-System-Id": "sys_hms", "X-System-Secret": "wrong-secret"}
    assert client.post("/api/integrations/outbox/retry", headers=wrong).status_code == 403


# ---------- production start-up ----------

def test_production_refuses_to_start_without_a_session_secret(tmp_path):
    backend = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k not in ("SESSION_SECRET", "TEST_DATABASE_URL")}
    env.update(MEDIBYTES_ENV="production", DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/p.db", CLINICAL_PG_SCHEMA="0")
    result = subprocess.run([sys.executable, "-c", "import app.main"], cwd=backend, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode != 0
    assert "SESSION_SECRET must be set" in result.stderr


# ---------- sign-in throttling ----------

class _Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(login_limits, "_now", fake)
    return fake


def _limits(monkeypatch, **values):
    monkeypatch.setattr(login_limits, "settings", dataclasses.replace(settings, **values))


def test_an_account_cools_down_after_repeated_failures_even_for_the_right_password(browser, clock):
    page = browser()
    for _ in range(settings.login_max_failures_per_account):
        assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401
    refused = sign_in(page, SENIOR)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert "set-cookie" not in refused.headers


def test_an_unknown_name_cools_down_exactly_like_a_real_account(browser, clock):
    """The answers never tell whether the account exists."""
    page = browser()
    answers = {}
    for name in (SENIOR, "u_nobody"):
        answers[name] = [sign_in(page, name, "wrong-password-123") for _ in range(settings.login_max_failures_per_account + 1)]
    for real, unknown in zip(answers[SENIOR], answers["u_nobody"]):
        assert (real.status_code, real.json(), real.headers.get("retry-after")) == (unknown.status_code, unknown.json(), unknown.headers.get("retry-after"))
    assert answers[SENIOR][-1].status_code == 429


def test_the_user_name_is_counted_whatever_its_case(browser, clock):
    page = browser()
    for i in range(settings.login_max_failures_per_account):
        sign_in(page, SENIOR.upper() if i % 2 else SENIOR, "wrong-password-123")
    assert sign_in(page, SENIOR).status_code == 429


def test_a_cooldown_ends_doubles_on_repeat_and_success_clears_the_count(browser, clock, monkeypatch):
    _limits(monkeypatch, login_cooldown_seconds=60)
    page = browser()
    for _ in range(settings.login_max_failures_per_account):
        sign_in(page, SENIOR, "wrong-password-123")
    assert sign_in(page, SENIOR).status_code == 429
    clock.now += 61
    assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401  # one more failure: now 120 s
    assert sign_in(page, SENIOR).status_code == 429
    clock.now += 61
    assert sign_in(page, SENIOR).status_code == 429
    clock.now += 60
    assert sign_in(page, SENIOR).status_code == 200  # cooled down: the right password works
    for _ in range(settings.login_max_failures_per_account - 1):
        assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401  # count started again


def test_cooldowns_never_exceed_fifteen_minutes(browser, clock, monkeypatch):
    _limits(monkeypatch, login_cooldown_seconds=600, login_max_failures_per_account=1)
    page = browser()
    for _ in range(4):
        sign_in(page, SENIOR, "wrong-password-123")
        clock.now += 15 * 60 + 1
    sign_in(page, SENIOR, "wrong-password-123")
    assert int(sign_in(page, SENIOR).headers["retry-after"]) <= 15 * 60 + 1
    clock.now += 15 * 60 + 1
    assert sign_in(page, SENIOR).status_code == 200


def test_old_failures_are_forgotten_after_the_window(browser, clock):
    page = browser()
    for _ in range(settings.login_max_failures_per_account - 1):
        sign_in(page, SENIOR, "wrong-password-123")
    clock.now += login_limits.WINDOW_SECONDS + 1
    assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401
    assert sign_in(page, SENIOR).status_code == 200


def test_failures_on_many_names_never_lock_out_another_account(browser, clock):
    """No per-address counter: staff share one address (and, behind Railway, so does everyone)."""
    page = browser()
    for i in range(30):
        assert sign_in(page, f"u_guess_{i}", "wrong-password-123").status_code == 401
    assert sign_in(page, NURSE).status_code == 200
    assert sign_in(browser(), JUNIOR).status_code == 200


def test_too_long_input_is_refused_before_any_password_check(browser, monkeypatch):
    monkeypatch.setattr(auth, "_verify", lambda *a: pytest.fail("hashed a refused sign-in"))
    page = browser()
    too_long_password = sign_in(page, SENIOR, "x" * (auth.MAX_PASSWORD_LENGTH + 1))
    too_long_name = page.post("/api/auth/login", json={"username": "u" * 255, "password": PASSWORD}, headers=CSRF)
    assert too_long_password.status_code == too_long_name.status_code == 400
    assert "x" * 50 not in too_long_password.text  # the input is not echoed back


def test_a_password_at_the_length_limit_still_signs_in(browser):
    longest = "p" * auth.MAX_PASSWORD_LENGTH
    with SessionLocal() as db:
        auth.set_password(db, NURSE, longest)
    try:
        assert sign_in(browser(), NURSE, longest).status_code == 200
    finally:
        with SessionLocal() as db:
            auth.set_password(db, NURSE, PASSWORD)


def test_password_checks_running_at_once_are_capped(browser, monkeypatch):
    monkeypatch.setattr(login_limits, "_untrusted_slots", threading.BoundedSemaphore(2))
    running, peak, guard = [0], [0], threading.Lock()
    real_verify = auth._verify

    def slow_verify(*args):
        with guard:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with guard:
            running[0] -= 1
        return real_verify(*args)

    monkeypatch.setattr(auth, "_verify", slow_verify)
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda i: sign_in(browser(), f"u_parallel_{i}", "wrong-password-123").status_code, range(8)))
    assert codes == [401] * 8
    assert peak[0] == 2


def test_sign_in_says_busy_when_no_check_slot_frees_up(browser, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(login_limits, "_untrusted_slots", slots)
    monkeypatch.setattr(login_limits, "HASH_WAIT_SECONDS", 0.1)
    slots.acquire()
    try:
        busy = sign_in(browser(), SENIOR)
    finally:
        slots.release()
    assert busy.status_code == 503 and busy.headers["retry-after"] == "5"
    assert sign_in(browser(), SENIOR).status_code == 200


# ---------- device cookie (OWASP): an attacker cannot lock staff out of their own browser ----------

WRONG = "wrong-password-123"


def _lock_out_untrusted(browser, user_id: str) -> TestClient:
    """An attacker's browser fails until the account cools down for every browser without a device cookie."""
    attacker = browser()
    for _ in range(settings.login_max_failures_per_account):
        assert sign_in(attacker, user_id, WRONG).status_code == 401
    assert sign_in(attacker, user_id).status_code == 429  # even the right password
    return attacker


def _device_of(page) -> dict:
    return auth._device_signer.loads(page.cookies.get(auth.DEVICE_COOKIE))


def _with_device(browser, value: str) -> TestClient:
    page = browser()
    page.cookies.set(auth.DEVICE_COOKIE, value)
    return page


def test_sign_in_sets_a_signed_random_device_cookie_with_strict_flags(browser):
    response = sign_in(browser(), SENIOR)
    header = next(h for h in response.headers.get_list("set-cookie") if h.startswith(auth.DEVICE_COOKIE + "="))
    flags = {part.strip().lower() for part in header.split(";")[1:]}
    assert {"httponly", "samesite=strict", "path=/api/auth/login", "max-age=2592000"} <= flags
    page = browser()
    page.cookies.set(auth.DEVICE_COOKIE, header.split(";")[0].split("=", 1)[1])
    data = _device_of(page)
    assert data["t"] == settings.tenant_id and list(data["d"]) == [SENIOR]
    entry = data["d"][SENIOR]
    assert len(entry["n"]) >= 22  # 128 random bits
    assert abs(entry["exp"] - (time.time() + 30 * 86400)) < 60
    assert PASSWORD not in header


def test_production_marks_the_device_cookie_secure(tmp_path):
    from .test_phase1_auth_hardening import production_check  # names and flags are fixed at start-up: a real process

    header = next(h for h in production_check(tmp_path)["set_cookie"] if h.startswith("__Secure-mb_device="))
    assert "secure" in {part.strip().lower() for part in header.split(";")}


def test_a_trusted_browser_signs_in_while_an_attacker_has_locked_the_account(browser, clock):
    staff = signed_in(browser, SENIOR)
    attacker = _lock_out_untrusted(browser, SENIOR)
    assert sign_in(staff, SENIOR).status_code == 200
    assert sign_in(attacker, SENIOR).status_code == 429  # the staff member's success does not lift the lock
    assert sign_in(browser(), SENIOR).status_code == 429  # nor for any other browser without the cookie


def test_a_device_cookie_never_replaces_the_password(browser, clock):
    staff = signed_in(browser, SENIOR)
    staff.post("/api/auth/logout", headers=CSRF)
    for _ in range(settings.login_max_failures_per_device):
        assert sign_in(staff, SENIOR, WRONG).status_code == 401
    assert staff.get("/api/auth/me").status_code == 401
    assert sign_in(staff, SENIOR).status_code == 429  # the browser's own counter now cools down
    assert sign_in(signed_in(browser, SENIOR), SENIOR).status_code == 200  # other browsers are unaffected


def test_a_device_cookie_is_trust_for_its_own_account_only(browser, clock):
    nurse_pc = signed_in(browser, NURSE)
    _lock_out_untrusted(browser, SENIOR)
    assert sign_in(nurse_pc, SENIOR).status_code == 429


def test_a_device_cookie_does_not_reach_a_deactivated_account(browser, clock):
    staff = signed_in(browser, JUNIOR)
    with SessionLocal() as db:
        db.get(StaffUser, JUNIOR).is_active = False
        db.commit()
    try:
        assert sign_in(staff, JUNIOR).status_code == 401
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, JUNIOR).is_active = True
            db.commit()
        identity.load_database_users()  # clinical mode: the directory follows the users table (AZ-17)


def _other_key_cookie() -> str:
    signer = itsdangerous.URLSafeTimedSerializer("another-key-" + "x" * 32, salt="medibytes.device-cookie")
    return signer.dumps({"t": settings.tenant_id, "d": {SENIOR: {"n": "n" * 22, "exp": int(time.time()) + 3600}}})


def _real_signer(payload) -> str:
    return auth._device_signer.dumps(payload)


@pytest.mark.parametrize("make_cookie", [
    pytest.param(lambda real: real[:-4] + ("AAAA" if not real.endswith("AAAA") else "BBBB"), id="tampered-signature"),
    pytest.param(lambda real: real.replace(real.split(".")[0], real.split(".")[0][:-2] + "xx", 1), id="tampered-payload"),
    pytest.param(lambda real: _other_key_cookie(), id="other-key"),
    pytest.param(lambda real: _real_signer({"t": "other-hospital", "d": _device_of_value(real)["d"]}), id="other-hospital"),
    pytest.param(lambda real: _real_signer({"t": settings.tenant_id, "d": {SENIOR: {"n": "short", "exp": 2**40}}}), id="short-nonce"),
    pytest.param(lambda real: _real_signer({"t": settings.tenant_id, "d": {SENIOR: {"n": "n" * 22, "exp": "never"}}}), id="bad-expiry"),
    pytest.param(lambda real: _real_signer({"t": settings.tenant_id, "d": [SENIOR]}), id="wrong-shape"),
    pytest.param(lambda real: _real_signer("just a string"), id="not-an-object"),
    pytest.param(lambda real: "garbage", id="garbage"),
    pytest.param(lambda real: "", id="empty"),
])
def test_a_tampered_forged_or_malformed_device_cookie_counts_as_untrusted(browser, clock, make_cookie):
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)
    _lock_out_untrusted(browser, SENIOR)
    response = sign_in(_with_device(browser, make_cookie(real)), SENIOR)
    assert response.status_code == 429, response.text  # treated as no cookie: never trusted, never a 500
    assert sign_in(_with_device(browser, real), SENIOR).status_code == 200  # the genuine cookie still works


def _device_of_value(value: str) -> dict:
    return auth._device_signer.loads(value)


def test_a_device_cookie_expires_after_thirty_days(browser, clock, monkeypatch):
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)
    _lock_out_untrusted(browser, SENIOR)
    start = time.time()
    monkeypatch.setattr(auth, "_epoch", lambda: start + 29 * 86400)
    assert sign_in(_with_device(browser, real), SENIOR).status_code == 200
    monkeypatch.setattr(auth, "_epoch", lambda: start + 31 * 86400)
    assert sign_in(_with_device(browser, real), SENIOR).status_code == 429


def test_each_success_rotates_the_nonce_and_a_shared_computer_keeps_each_account(browser, clock):
    page = signed_in(browser, NURSE)
    first = _device_of(page)["d"][NURSE]["n"]
    assert sign_in(page, SENIOR).status_code == 200
    assert sign_in(page, NURSE).status_code == 200
    entries = _device_of(page)["d"]
    assert set(entries) == {NURSE, SENIOR} and entries[NURSE]["n"] != first
    for user_id in (NURSE, SENIOR):
        _lock_out_untrusted(browser, user_id)
        assert sign_in(page, user_id).status_code == 200


def test_a_shared_computer_remembers_at_most_ten_accounts(browser):
    names = [f"u_device_{i}" for i in range(auth.MAX_DEVICE_ACCOUNTS + 2)]
    value = None
    for name in names:
        value = auth.device_cookie(value, name)
    assert list(_device_of_value(value)["d"]) == names[-auth.MAX_DEVICE_ACCOUNTS:]


def test_repeated_attacks_double_the_lock_and_the_trusted_browser_gets_in_every_time(browser, clock, monkeypatch):
    _limits(monkeypatch, login_cooldown_seconds=60)
    staff = signed_in(browser, SENIOR)
    attacker = browser()
    for _ in range(settings.login_max_failures_per_account):
        assert sign_in(attacker, SENIOR, WRONG).status_code == 401
    waits = []
    for _ in range(4):
        refused = sign_in(attacker, SENIOR)
        assert refused.status_code == 429
        waits.append(int(refused.headers["retry-after"]))
        assert sign_in(staff, SENIOR).status_code == 200
        clock.now += waits[-1]
        assert sign_in(attacker, SENIOR, WRONG).status_code == 401  # the next try after each lock fails again
    assert waits == [61, 121, 241, 481]


def _count_password_checks(monkeypatch) -> list[int]:
    calls, guard, real_verify = [0], threading.Lock(), auth._verify

    def counted(*args):
        with guard:
            calls[0] += 1
        return real_verify(*args)

    monkeypatch.setattr(auth, "_verify", counted)
    return calls


def test_simultaneous_wrong_attempts_from_untrusted_browsers_get_exactly_the_limit(browser, monkeypatch):
    calls = _count_password_checks(monkeypatch)
    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = sorted(pool.map(lambda _: sign_in(browser(), SENIOR, WRONG).status_code, range(20)))
    limit = settings.login_max_failures_per_account
    assert codes == [401] * limit + [429] * (20 - limit)
    assert calls[0] == limit


def test_simultaneous_wrong_attempts_from_one_trusted_browser_get_exactly_its_limit(browser, monkeypatch):
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)
    calls = _count_password_checks(monkeypatch)
    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = sorted(pool.map(lambda _: sign_in(_with_device(browser, real), SENIOR, WRONG).status_code, range(20)))
    limit = settings.login_max_failures_per_device
    assert codes == [401] * limit + [429] * (20 - limit)
    assert calls[0] == limit


def test_simultaneous_right_and_wrong_attempts_sign_in_the_trusted_browser(browser, clock):
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)

    def attempt(i):
        if i == 10:
            return "staff", sign_in(_with_device(browser, real), SENIOR).status_code
        return "attacker", sign_in(browser(), SENIOR, WRONG).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))
    assert ("staff", 200) in results
    assert sum(code == 401 for who, code in results if who == "attacker") == settings.login_max_failures_per_account


def test_trusted_browsers_keep_their_own_check_slots_when_unknown_browsers_flood(browser, monkeypatch):
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(login_limits, "_untrusted_slots", slots)
    monkeypatch.setattr(login_limits, "HASH_WAIT_SECONDS", 0.1)
    slots.acquire()
    try:
        assert sign_in(browser(), SENIOR).status_code == 503
        assert sign_in(_with_device(browser, real), SENIOR).status_code == 200
    finally:
        slots.release()


def test_an_unknown_name_with_a_device_cookie_answers_like_a_real_one(browser, clock):
    """A device cookie for one account gives no hint about whether another name exists."""
    real = signed_in(browser, SENIOR).cookies.get(auth.DEVICE_COOKIE)
    answers = {}
    for name in (JUNIOR, "u_nobody"):
        page = _with_device(browser, real)
        answers[name] = [sign_in(page, name, WRONG) for _ in range(settings.login_max_failures_per_account + 1)]
    for real_answer, unknown in zip(answers[JUNIOR], answers["u_nobody"]):
        assert (real_answer.status_code, real_answer.json(), real_answer.headers.get("retry-after")) == (
            unknown.status_code, unknown.json(), unknown.headers.get("retry-after"))


# ---------- start-up configuration ----------

GOOD = {"session_secret": "s" * 32, "system_link_secret": "k" * 32}


@pytest.mark.parametrize("env, values, under_pytest, refused", [
    ("", {}, False, False),
    ("development", {}, False, False),
    ("test", {}, True, False),
    ("test", {}, False, True),                     # test mode outside the automated tests
    ("prod", {}, False, True),                     # unknown name: refused, not treated as development
    ("staging", {}, False, True),
    ("production", GOOD, False, False),
    ("production", {}, False, True),               # no secrets
    ("production", {**GOOD, "session_secret": "short"}, False, True),
    ("production", {**GOOD, "system_link_secret": ""}, False, True),
    ("production", {"session_secret": "z" * 40, "system_link_secret": "z" * 40}, False, True),  # the same value twice
])
def test_startup_refuses_unsafe_configurations(env, values, under_pytest, refused):
    # These cases are about secrets and names, so the database is fixed rather than read from the environment (which is
    # plain PostgreSQL in one CI job, refused in production by AZ-14): the production shape, clinical PostgreSQL with a
    # separate owner login for migrations (Phase 4). SQLite in production is AUD-05, PostgreSQL without the schema AZ-14.
    config = dataclasses.replace(Settings(), medibytes_env=env, database_url="postgresql+psycopg://medibytes_app:a@localhost/medibytes",
                                 clinical_pg_schema=True, migration_database_url="postgresql+psycopg://owner:o@localhost/other",
                                 **{"session_secret": "", "system_link_secret": "", **PRODUCTION_SECURITY, **values})
    problems = startup_problems(config, under_pytest=under_pytest)
    assert bool(problems) is refused, problems
    assert not any(v and v in p for v in values.values() for p in problems)  # secrets never in the message


def _start(tmp_path, **env_values):
    backend = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL",)}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/p.db", CLINICAL_PG_SCHEMA="0", SESSION_SECRET="", SYSTEM_LINK_SECRET="")
    env.update(env_values)
    return subprocess.run([sys.executable, "-c", "import app.main"], cwd=backend, env=env, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("value", [" Test ", "TEST", " PRODUCTION ", "Prod"])
def test_the_server_refuses_to_start_in_test_mode_or_unsafe_production_in_any_case(tmp_path, value):
    result = _start(tmp_path, MEDIBYTES_ENV=value)
    assert result.returncode != 0
    assert "Refusing to start" in result.stderr


def test_production_with_both_secrets_starts_and_development_needs_none(tmp_path):
    # Production on SQLite starts only as a declared demo (AUD-05; see test_aud05_sqlite_production.py).
    assert _start(tmp_path, MEDIBYTES_ENV=" Production ", SESSION_SECRET="s" * 32, SYSTEM_LINK_SECRET="k" * 32, DEMO_SQLITE_OK="1",
                  **PRODUCTION_SECURITY_ENV).returncode == 0
    assert _start(tmp_path, MEDIBYTES_ENV="").returncode == 0
    assert _start(tmp_path, MEDIBYTES_ENV="development").returncode == 0


# ---------- server-side sessions (user_sessions) ----------

def _sid(page) -> str:
    """The session id inside a browser's signed cookie (the part before the timestamp and signature)."""
    return json.loads(base64.b64decode(page.cookies.get("mb_session").split(".")[0]))["sid"]


def _row(page) -> UserSession | None:
    with SessionLocal() as db:
        return db.get(UserSession, auth._id_hash(_sid(page)))


def _forged(payload: dict) -> str:
    """A cookie signed with the real test secret, as SessionMiddleware signs one."""
    data = base64.b64encode(json.dumps(payload).encode())
    return itsdangerous.TimestampSigner(settings.session_secret).sign(data).decode()


def _copy_of(browser, page) -> TestClient:
    copy = browser()
    copy.cookies.set("mb_session", page.cookies.get("mb_session"))
    return copy


def test_sign_in_stores_only_the_hash_of_a_random_256_bit_session_id(browser):
    page = signed_in(browser, SENIOR)
    session_id = _sid(page)
    assert len(base64.urlsafe_b64decode(session_id + "=")) == 32
    payload = json.loads(base64.b64decode(page.cookies.get("mb_session").split(".")[0]))
    assert set(payload) == {"sid", "tenant_id"}  # no user id, role or time in the cookie
    row = _row(page)
    assert row.id_hash == hashlib.sha256(session_id.encode()).digest() and row.user_id == SENIOR
    assert row.revoked_at is None and row.expires_at - row.created_at == timedelta(seconds=settings.session_max_age_seconds)
    with SessionLocal() as db:
        stored = [bytes(h) for h in db.scalars(select(UserSession.id_hash))]
    assert session_id.encode() not in stored
    assert signed_in(browser, SENIOR).cookies.get("mb_session") != page.cookies.get("mb_session")


def test_logout_ends_the_original_and_every_copied_cookie(browser):
    page = signed_in(browser, SENIOR)
    copy = _copy_of(browser, page)
    assert copy.get("/api/auth/me").status_code == 200
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert page.get("/api/auth/me").status_code == 401
    assert copy.get("/api/auth/me").status_code == 401
    assert copy.get("/api/meta").status_code == 401


def test_logout_records_the_reason_on_the_session_row(browser):
    page = signed_in(browser, NURSE)
    session_id = _sid(page)
    page.post("/api/auth/logout", headers=CSRF)
    with SessionLocal() as db:
        row = db.get(UserSession, auth._id_hash(session_id))
    assert row.revoked_at is not None and row.revoked_reason == "logout"


def test_a_password_change_ends_every_session_of_that_user_only(browser):
    first, second, other = signed_in(browser, SENIOR), signed_in(browser, SENIOR), signed_in(browser, NURSE)
    ids = [_sid(first), _sid(second)]
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, "test-only-password-2")
    assert first.get("/api/auth/me").status_code == 401
    assert second.get("/api/auth/me").status_code == 401
    assert other.get("/api/auth/me").status_code == 200
    with SessionLocal() as db:
        assert {db.get(UserSession, auth._id_hash(i)).revoked_reason for i in ids} == {"password_change"}
    assert sign_in(browser(), SENIOR, "test-only-password-2").status_code == 200


def test_deactivating_a_user_ends_their_sessions_at_once_and_for_good(browser):
    page = signed_in(browser, NURSE)
    session_id = _sid(page)
    copy = _copy_of(browser, page)
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).is_active = False
        db.commit()
    try:
        assert page.get("/api/auth/me").status_code == 401  # the very next request, no restart
        with SessionLocal() as db:
            assert db.get(UserSession, auth._id_hash(session_id)).revoked_reason == "deactivated"
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, NURSE).is_active = True
            db.commit()
        identity.load_database_users()  # clinical mode: the directory follows the users table (AZ-17)
    assert copy.get("/api/auth/me").status_code == 401  # reactivating does not bring the session back


def test_a_revoked_session_is_refused(browser):
    page = signed_in(browser, SENIOR)
    with SessionLocal() as db:
        auth.revoke_user_sessions(db, SENIOR, "logout")
        db.commit()
    assert page.get("/api/auth/me").status_code == 401


@pytest.mark.parametrize("payload", [
    {"sid": "unknown-session-id", "tenant_id": settings.tenant_id},
    {"sid": "", "tenant_id": settings.tenant_id},
    {"sid": 12345, "tenant_id": settings.tenant_id},
    {"tenant_id": settings.tenant_id},
    {"user_id": SENIOR, "tenant_id": settings.tenant_id, "issued_at": 2_000_000_000},  # the old cookie form
])
def test_an_unknown_or_old_style_session_is_refused_even_with_a_valid_signature(browser, payload):
    page = browser()
    page.cookies.set("mb_session", _forged(payload))
    assert page.get("/api/auth/me").status_code == 401
    assert page.get("/api/audit").status_code == 401


def test_a_real_session_id_presented_for_another_hospital_is_refused(browser):
    page = signed_in(browser, SENIOR)
    stolen = browser()
    stolen.cookies.set("mb_session", _forged({"sid": _sid(page), "tenant_id": "other_hospital"}))
    assert stolen.get("/api/auth/me").status_code == 401
    assert page.get("/api/auth/me").status_code == 200


@pytest.mark.skipif(not settings.database_url.startswith("postgresql"), reason="tenant_id is a PostgreSQL column")
def test_a_session_row_of_another_hospital_is_never_found(browser):
    session_id, other = secrets.token_urlsafe(32), "other_hospital"
    now = auth._now()
    with owner_session() as db:  # the application login cannot write another hospital's rows
        if settings.clinical_pg_schema:
            db.execute(text("INSERT INTO tenants (id, name, timezone, environment) VALUES (:t, 'Other', 'Asia/Kolkata', 'demo') "
                            "ON CONFLICT (id) DO NOTHING"), {"t": other})
            db.execute(text("INSERT INTO users (tenant_id, id, display_name, role) VALUES (:t, :u, 'Other', 'senior_doctor') "
                            "ON CONFLICT DO NOTHING"), {"t": other, "u": SENIOR})
        db.add(UserSession(tenant_id=other, id_hash=auth._id_hash(session_id), user_id=SENIOR,
                           created_at=now, last_seen_at=now, expires_at=now + timedelta(hours=1)))
        db.commit()
    try:
        page = browser()
        page.cookies.set("mb_session", _forged({"sid": session_id, "tenant_id": settings.tenant_id}))
        assert page.get("/api/auth/me").status_code == 401
    finally:
        with owner_session() as db:
            db.execute(text("DELETE FROM user_sessions WHERE tenant_id = :t"), {"t": other})
            if settings.clinical_pg_schema:
                db.execute(text("DELETE FROM users WHERE tenant_id = :t"), {"t": other})
                db.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": other})
            db.commit()


def test_last_seen_is_written_at_most_once_a_minute(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    first = _row(page).last_seen_at
    assert page.get("/api/auth/me").status_code == 200
    assert _row(page).last_seen_at == first
    start = auth._now()
    monkeypatch.setattr(auth, "_now", lambda: start + timedelta(seconds=59))
    page.get("/api/auth/me")
    assert _row(page).last_seen_at == first
    monkeypatch.setattr(auth, "_now", lambda: start + timedelta(seconds=61))
    page.get("/api/auth/me")
    assert _row(page).last_seen_at > first


def test_cleanup_deletes_only_sessions_that_ended_over_a_week_ago(browser):
    now = auth._now()
    week = auth.KEEP_ENDED_SESSIONS
    cases = {
        "expired-long-ago": dict(expires_at=now - week - timedelta(hours=1)),
        "revoked-long-ago": dict(expires_at=now + timedelta(hours=1), revoked_at=now - week - timedelta(hours=1), revoked_reason="logout"),
        "expired-recently": dict(expires_at=now - timedelta(hours=1)),
        "revoked-recently": dict(expires_at=now + timedelta(hours=1), revoked_at=now - timedelta(days=1), revoked_reason="logout"),
        "open": dict(expires_at=now + timedelta(hours=1)),
    }
    with SessionLocal() as db:
        for name, values in cases.items():
            created = values["expires_at"] - timedelta(hours=8)
            db.add(UserSession(id_hash=auth._id_hash(name), user_id=SENIOR, created_at=created, last_seen_at=created, **values))
        db.commit()
        assert auth.delete_ended_sessions(db) >= 2
        kept = {name for name in cases if db.get(UserSession, auth._id_hash(name)) is not None}
        db.execute(UserSession.__table__.delete().where(UserSession.id_hash.in_([auth._id_hash(n) for n in kept])))
        db.commit()
    assert kept == {"expired-recently", "revoked-recently", "open"}


def test_reset_workspace_keeps_everyone_signed_in(browser):
    admin, nurse = signed_in(browser, ADMIN), signed_in(browser, NURSE)
    assert admin.post("/api/auth/reauth", json={"password": PASSWORD}, headers=CSRF).status_code == 200  # Phase 2 high-risk action
    assert admin.post("/api/demo/reset?mode=rehearsal", headers=CSRF).status_code == 200
    assert admin.get("/api/auth/me").status_code == 200
    assert nurse.get("/api/auth/me").json()["user"]["id"] == NURSE
    assert _row(nurse).revoked_at is None


def test_all_four_roles_keep_their_permissions_through_a_session_row(browser):
    # Today's PERMISSIONS table, pinned: a session must never widen or narrow what a role may do.
    # Admin gained manage_accounts (Phase 2) and review_care_team; lost progress_report and upload_document (D-AZ-12)
    expected = {ADMIN: 10, SENIOR: 27, JUNIOR: 17, NURSE: 7}
    for user_id, count in expected.items():
        page = signed_in(browser, user_id)
        me = page.get("/api/auth/me").json()
        role = identity.DIRECTORY[user_id].role
        assert me["user"]["role"] == role
        assert me["allowed_actions"] == sorted(a for a, roles in identity.PERMISSIONS.items() if role in roles)
        assert len(me["allowed_actions"]) == count
        assert page.get("/api/audit").status_code == (200 if user_id == ADMIN else 403)
        assert page.get("/api/hospital/dashboard").status_code == (200 if user_id in (ADMIN, SENIOR) else 403)


def test_sign_in_limits_still_apply_with_server_side_sessions(browser):
    page = browser()
    codes = [sign_in(page, JUNIOR, "wrong-password-123").status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    with SessionLocal() as db:
        assert not db.scalars(select(UserSession).where(UserSession.user_id == JUNIOR, UserSession.revoked_at.is_(None))).all()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_restart_keeps_valid_sessions_and_revoked_ones_stay_ended(tmp_path):
    """A real server process, stopped and started again on the same database and secret."""
    backend = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k != "TEST_DATABASE_URL"}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/restart.db", CLINICAL_PG_SCHEMA="0", MEDIBYTES_ENV="",
               UPLOADS_DIR=str(tmp_path / "uploads"), SESSION_SECRET="restart-test-session-secret-0123456789",
               MEDIBYTES_BACKGROUND="0", WALK_PASSWORD=PASSWORD)
    setup = ("import os; from app.db import SessionLocal, init_db; from app.services import auth; init_db(); "
             "db = SessionLocal(); auth.set_password(db, 'u_arjun', os.environ['WALK_PASSWORD']); db.close()")
    subprocess.run([sys.executable, "-c", setup], cwd=backend, env=env, check=True, capture_output=True, timeout=120)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"

    def serve():
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=backend, env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(240):
            try:
                if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                    return server
            except httpx.TransportError:
                time.sleep(0.5)
        server.kill()
        raise AssertionError("server did not start")

    server = serve()
    try:
        kept, ended = httpx.Client(base_url=base), httpx.Client(base_url=base)
        for page in (kept, ended):
            assert page.post("/api/auth/login", json={"username": SENIOR, "password": PASSWORD}, headers=CSRF).status_code == 200
        ended_cookie = ended.cookies.get("mb_session")
        assert ended.post("/api/auth/logout", headers=CSRF).status_code == 200
    finally:
        server.terminate()
        server.wait(timeout=30)
    server = serve()
    try:
        assert kept.get("/api/auth/me").json()["user"]["id"] == SENIOR
        replay = httpx.Client(base_url=base, cookies={"mb_session": ended_cookie})
        assert replay.get("/api/auth/me").status_code == 401
    finally:
        server.terminate()
        server.wait(timeout=30)


def test_signing_in_over_a_live_session_revokes_it(browser):
    """Another sign-in in the same browser ends the open session, so a copy of its cookie stops working too."""
    page = signed_in(browser, NURSE)
    old = _sid(page)
    copy = browser()
    copy.cookies.set(auth.SESSION_COOKIE, page.cookies.get(auth.SESSION_COOKIE))
    assert copy.get("/api/auth/me").status_code == 200
    assert page.post("/api/auth/login", json={"username": SENIOR, "password": PASSWORD}, headers=CSRF).status_code == 200
    with SessionLocal() as db:
        row = db.get(UserSession, auth._id_hash(old))
    assert row.revoked_at is not None and row.revoked_reason == "logout"
    assert copy.get("/api/auth/me").status_code == 401
    assert page.get("/api/auth/me").json()["user"]["id"] == SENIOR
