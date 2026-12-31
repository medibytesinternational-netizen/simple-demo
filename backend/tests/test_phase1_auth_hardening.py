"""Authentication hardening, Phase 1 of the approved security plan: idle timeout, no-store and Clear-Site-Data,
sign-in security events, the 15-character policy, NFKC passwords with hash upgrades, and the production cookie flags.

Each test uses its own ``TestClient`` as a browser (cookies kept, no X-User-Id).
"""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from app.config import hospital_today, settings
from app.db import SessionLocal
from app.main import BACKGROUND_HEADER, app
from app.models import StaffUser, UserSession
from app.services import auth, login_limits, security_events

from .helpers import ADMIN, JUNIOR, NURSE, PRODUCTION_SECURITY_ENV, SENIOR

# Test-only passwords. Never use a real password in test code.
PASSWORD = "test-only-password-1"
CSRF = {"X-Requested-With": "MediBytes"}
BACKGROUND = {BACKGROUND_HEADER: "1"}
IDLE = timedelta(seconds=settings.session_idle_seconds)


@pytest.fixture(autouse=True)
def _fresh_limits():
    login_limits.reset()
    security_events.reset()
    yield
    login_limits.reset()
    security_events.reset()


@pytest.fixture()
def browser(client):
    with SessionLocal() as db:
        for user_id in (ADMIN, SENIOR, JUNIOR, NURSE):
            auth.set_password(db, user_id, PASSWORD)
    return lambda: TestClient(app)


@pytest.fixture()
def events():
    """The security events written during the test, as parsed JSON, plus the raw lines."""
    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Keep()
    security_events.log.addHandler(handler)
    try:
        yield lines
    finally:
        security_events.log.removeHandler(handler)


def sign_in(page, user_id, password=PASSWORD):
    return page.post("/api/auth/login", json={"username": user_id, "password": password}, headers=CSRF)


def signed_in(browser, user_id):
    page = browser()
    assert sign_in(page, user_id).status_code == 200
    return page


def _row(page) -> UserSession:
    """The session row behind a browser's cookie (Starlette's cookie: base64 JSON, then timestamp and signature)."""
    payload = page.cookies.get("mb_session").split(".")[0]
    data = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4)))
    with SessionLocal() as db:
        return db.get(UserSession, auth._id_hash(data["sid"]))


def _at(monkeypatch, moment):
    monkeypatch.setattr(auth, "_now", lambda: moment)


# ---------- Task 1: idle timeout ----------

def test_an_idle_session_is_ended_on_the_server(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    start = auth._now()
    _at(monkeypatch, start + IDLE + timedelta(seconds=1))
    seen = _row_by_user(SENIOR).last_seen_at
    assert page.get("/api/auth/me").status_code == 401
    _at(monkeypatch, start + IDLE * 3)
    assert page.get("/api/auth/me").status_code == 401  # a refused request never counts as activity, so it stays ended
    row = _row_by_user(SENIOR)
    assert row.last_seen_at == seen and row.revoked_at is None  # not a revoke: 0009's CHECK has no "idle" reason
    assert row.expires_at - row.created_at < timedelta(seconds=settings.session_max_age_seconds)  # its end was brought forward


def test_raising_the_idle_limit_later_does_not_revive_an_idle_session(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    start = auth._now()
    _at(monkeypatch, start + IDLE + timedelta(seconds=1))
    assert page.get("/api/auth/me").status_code == 401
    monkeypatch.setattr(auth, "settings", dataclasses.replace(settings, session_idle_seconds=settings.session_idle_seconds * 10))
    assert page.get("/api/auth/me").status_code == 401
    _at(monkeypatch, start + timedelta(seconds=1))  # even with the clock wound back to well inside the old limit
    assert page.get("/api/auth/me").status_code == 401


def _row_by_user(user_id) -> UserSession:
    with SessionLocal() as db:
        return db.query(UserSession).filter(UserSession.user_id == user_id).order_by(UserSession.created_at.desc()).first()


@pytest.mark.parametrize("path", ["/api/meta", "/api/patients", "/api/audit"])
def test_the_idle_limit_applies_to_every_protected_route(browser, monkeypatch, path):
    page = signed_in(browser, ADMIN)
    _at(monkeypatch, auth._now() + IDLE + timedelta(minutes=2))
    assert page.get(path).status_code == 401


def test_activity_keeps_a_session_open(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    start = auth._now()
    for minutes in (20, 40, 60, 80):  # each request well inside the limit of the one before
        _at(monkeypatch, start + timedelta(minutes=minutes))
        assert page.get("/api/meta").status_code == 200


def test_background_refreshes_do_not_keep_a_session_open(browser, monkeypatch):
    page = signed_in(browser, NURSE)
    first_seen = _row(page).last_seen_at
    start = auth._now()
    for minutes in (5, 15, 25):
        _at(monkeypatch, start + timedelta(minutes=minutes))
        assert page.get("/api/meta", headers=BACKGROUND).status_code == 200  # still checked and answered
    assert _row(page).last_seen_at == first_seen
    _at(monkeypatch, start + IDLE + timedelta(seconds=1))
    assert page.get("/api/meta", headers=BACKGROUND).status_code == 401


def test_the_background_mark_cannot_revive_or_extend_a_session(browser, monkeypatch):
    page = signed_in(browser, NURSE)
    _at(monkeypatch, auth._now() + IDLE + timedelta(seconds=1))
    assert page.get("/api/meta", headers={BACKGROUND_HEADER: "0"}).status_code == 401  # any other value is ordinary


def test_the_absolute_limit_still_applies_to_an_active_session(browser, monkeypatch):
    page = signed_in(browser, SENIOR)
    start = auth._now()
    minutes = 20
    while minutes * 60 < settings.session_max_age_seconds:
        _at(monkeypatch, start + timedelta(minutes=minutes))
        assert page.get("/api/meta").status_code == 200
        minutes += 20
    _at(monkeypatch, start + timedelta(seconds=settings.session_max_age_seconds + 1))
    assert page.get("/api/meta").status_code == 401


def test_requests_at_the_idle_limit_at_once_all_fail_closed(browser, monkeypatch):
    page = signed_in(browser, JUNIOR)
    cookie = page.cookies.get("mb_session")
    _at(monkeypatch, auth._now() + IDLE + timedelta(seconds=1))

    def call(_):
        other = TestClient(app)
        other.cookies.set("mb_session", cookie)
        return other.get("/api/meta").status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(call, range(4))) == {401}
    assert _row_by_user(JUNIOR).revoked_at is None  # ended by its end date, never by a revoke reason


# ---------- Task 2: no-store and Clear-Site-Data ----------

def test_api_answers_are_never_cached(browser):
    page = signed_in(browser, ADMIN)
    for response in (page.get("/api/auth/me"), page.get("/api/patients"), TestClient(app).get("/api/patients"),
                     TestClient(app).get("/api/health")):
        assert response.headers["Cache-Control"] == "no-store", response.request.url


def test_pages_outside_the_api_keep_normal_caching(client):
    assert client.get("/not-an-api-page").headers.get("Cache-Control") != "no-store"


def test_sign_out_revokes_the_session_and_clears_the_browser_cache(browser):
    page = signed_in(browser, SENIOR)
    response = page.post("/api/auth/logout", headers=CSRF)
    assert response.status_code == 200
    assert response.headers["Clear-Site-Data"] == '"cache"'
    assert response.headers["Cache-Control"] == "no-store"
    assert _row_by_user(SENIOR).revoked_reason == "logout"
    assert page.get("/api/auth/me").status_code == 401


# ---------- Task 3: security events ----------

def _parsed(lines):
    return [json.loads(line) for line in lines]


def test_a_failed_sign_in_for_a_real_account_is_recorded_without_secrets(browser, events):
    page = browser()
    assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401
    [event] = _parsed(events)
    assert event["event"] == "sign_in_failed" and event["status"] == 401 and event["account"] == SENIOR
    assert event["trusted_device"] is False and event["tenant"] == settings.tenant_id
    assert len(event["name_fp"]) == 12 and event["request_id"]
    assert "wrong-password-123" not in events[0] and SENIOR not in event["name_fp"]


def test_a_failed_sign_in_for_an_unknown_name_never_stores_the_typed_name(browser, events):
    typed = "Maybe-A-Password-Typed-As-Name"
    assert sign_in(browser(), typed, "anything-at-all-1").status_code == 401
    [event] = _parsed(events)
    assert event["account"] is None
    assert typed.lower() not in events[0] and typed not in events[0] and "anything-at-all-1" not in events[0]


def test_a_successful_sign_in_writes_no_security_event(browser, events):
    signed_in(browser, NURSE)
    assert events == []


def test_throttled_sign_ins_are_recorded_once_a_minute_with_a_repeat_count(browser, events, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(security_events, "_now", lambda: clock[0])
    page = browser()
    codes = [sign_in(page, JUNIOR, "wrong-password-123").status_code for _ in range(8)]
    assert codes == [401] * 5 + [429] * 3
    throttled = [e for e in _parsed(events) if e["event"] == "sign_in_throttled"]
    assert len(throttled) == 1 and throttled[0]["status"] == 429 and throttled[0]["retry_after"] > 0
    clock[0] += security_events.REPEAT_WINDOW_SECONDS + 1
    assert sign_in(page, JUNIOR, "wrong-password-123").status_code == 429
    later = [e for e in _parsed(events) if e["event"] == "sign_in_throttled"]
    assert len(later) == 2 and later[1]["repeats_not_logged"] == 2
    assert len([e for e in _parsed(events) if e["event"] == "sign_in_failed"]) == 5  # one per failure, no duplicates


def test_a_busy_sign_in_is_recorded(browser, events, monkeypatch):
    monkeypatch.setattr(login_limits, "_untrusted_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(login_limits, "HASH_WAIT_SECONDS", 0)
    login_limits._untrusted_slots.acquire()
    try:
        assert sign_in(browser(), SENIOR).status_code == 503
    finally:
        login_limits._untrusted_slots.release()
    [event] = _parsed(events)
    assert event["event"] == "sign_in_busy" and event["status"] == 503


def test_a_broken_security_log_never_changes_the_answer(browser, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("log store down")

    monkeypatch.setattr(security_events.log, "info", broken)
    page = browser()
    assert sign_in(page, SENIOR, "wrong-password-123").status_code == 401
    assert sign_in(page, SENIOR).status_code == 200


def test_a_failed_account_lookup_for_the_log_still_answers_401(browser, monkeypatch, events):
    def broken(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(auth, "account_id", broken)
    assert sign_in(browser(), SENIOR, "wrong-password-123").status_code == 401
    assert events == []  # the event is dropped, the refusal is not


def test_failed_sign_ins_are_still_not_in_the_audit_trail(browser):
    from app.models import AuditEntry

    with SessionLocal() as db:
        before = db.query(AuditEntry).count()
    assert sign_in(browser(), SENIOR, "wrong-password-123").status_code == 401
    with SessionLocal() as db:
        assert db.query(AuditEntry).count() == before  # Phase 5 decision unchanged


# ---------- Task 4: 15-character policy ----------

def test_a_password_needs_fifteen_characters():
    with pytest.raises(ValueError) as refused:
        auth.hash_password("fourteen-chars")
    assert "15" in str(refused.value) and "fourteen-chars" not in str(refused.value)
    assert auth.hash_password("fifteen-chars-x").startswith("$argon2id$")


def test_the_operator_command_applies_the_same_policy(client):
    with SessionLocal() as db, pytest.raises(ValueError):
        auth.set_password(db, NURSE, "only-12-chars")


def test_an_existing_shorter_password_still_signs_in(browser):
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).password_hash = auth._hasher.hash("old-12-chars")
        db.commit()
    assert sign_in(browser(), NURSE, "old-12-chars").status_code == 200


def test_the_minimum_counts_normalised_characters():
    # Two ligature characters each become two letters under NFKC: 13 typed characters, 15 normalised.
    assert len("ﬁﬂ-thirteen-c") == 13
    assert auth.hash_password("ﬁﬂ-thirteen-c")


# ---------- Task 5: NFKC and hash upgrades ----------

FULLWIDTH = "ｆｕｌｌｗｉｄｔｈ-password-1"  # NFKC turns the fullwidth letters into ASCII ones
ASCII = "fullwidth-password-1"


def test_a_password_set_one_way_signs_in_typed_the_other_way(browser):
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, FULLWIDTH)
    assert sign_in(browser(), SENIOR, ASCII).status_code == 200
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, ASCII)
    assert sign_in(browser(), SENIOR, FULLWIDTH).status_code == 200


def test_a_hash_stored_before_normalisation_still_signs_in_and_is_upgraded(browser):
    with SessionLocal() as db:
        db.get(StaffUser, JUNIOR).password_hash = auth._hasher.hash(FULLWIDTH)  # as typed, the way it used to be stored
        db.commit()
    assert sign_in(browser(), JUNIOR, FULLWIDTH).status_code == 200
    with SessionLocal() as db:
        stored = db.get(StaffUser, JUNIOR).password_hash
    assert auth._verify(stored, ASCII) and not auth._verify(stored, FULLWIDTH)


def test_a_hash_with_older_settings_is_upgraded_at_sign_in(browser):
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).password_hash = weak.hash(PASSWORD)
        db.commit()
    assert sign_in(browser(), NURSE).status_code == 200
    with SessionLocal() as db:
        stored = db.get(StaffUser, NURSE).password_hash
    assert stored.startswith("$argon2id$v=19$m=19456,t=2,p=1$") and auth._verify(stored, PASSWORD)


def test_a_current_hash_is_not_rewritten(browser):
    with SessionLocal() as db:
        before = db.get(StaffUser, SENIOR).password_hash
    assert sign_in(browser(), SENIOR).status_code == 200
    with SessionLocal() as db:
        assert db.get(StaffUser, SENIOR).password_hash == before


def test_a_failed_upgrade_keeps_the_old_hash_and_still_signs_in(browser, monkeypatch):
    weak_hash = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).password_hash = weak_hash
        db.commit()
    real = auth._hasher

    class NoNewHashes:
        def verify(self, *args):
            return real.verify(*args)

        def check_needs_rehash(self, *args):
            return real.check_needs_rehash(*args)

        def hash(self, *args):
            raise RuntimeError("cannot hash now")

    monkeypatch.setattr(auth, "_hasher", NoNewHashes())
    assert sign_in(browser(), NURSE).status_code == 200
    with SessionLocal() as db:
        assert db.get(StaffUser, NURSE).password_hash == weak_hash


def test_an_unknown_name_costs_as_many_checks_as_a_known_one(browser, monkeypatch):
    calls = []
    real = auth._verify
    monkeypatch.setattr(auth, "_verify", lambda *a: calls.append(1) or real(*a))
    for name in (SENIOR, "nobody-here"):
        calls.clear()
        assert sign_in(browser(), name, "ｗｒｏｎｇ-password-123").status_code == 401
        assert len(calls) == 2, name  # the normal form and the form as typed, for both


def test_the_argon2_setting_is_not_weakened():
    assert auth._hasher.time_cost == 2 and auth._hasher.memory_cost == 19456 and auth._hasher.parallelism == 1


# ---------- Task 6: production cookie flags and HSTS, on a real production-mode app ----------

PRODUCTION_CHECK = r"""
import json, logging, os
from fastapi.testclient import TestClient
from app.db import SessionLocal
from app.main import app
from app.services import auth
CSRF = {"X-Requested-With": "MediBytes"}
BASE = "https://medibytes.example"
events = []
class Keep(logging.Handler):
    def emit(self, record):
        events.append(json.loads(record.getMessage()))
security = logging.getLogger("medibytes.security")
security.addHandler(Keep())
security.setLevel(logging.INFO)
def wrong_password_with(cookies):  # whether the server read the device cookie, as the security log records it
    TestClient(app, base_url=BASE, cookies=cookies).post(
        "/api/auth/login", json={"username": "u_arjun", "password": "not-the-password-1"}, headers=CSRF)
    return events[-1]["trusted_device"]
with TestClient(app, base_url=BASE) as page:
    with SessionLocal() as db:
        auth.set_password(db, "u_arjun", os.environ["CHECK_PASSWORD"])
    login = page.post("/api/auth/login", json={"username": "u_arjun", "password": os.environ["CHECK_PASSWORD"]},
                      headers=CSRF)
    me = page.get("/api/auth/me")
    session, device = page.cookies.get("__Host-mb_session") or "", page.cookies.get("__Secure-mb_device") or ""
    # The same values under the pre-Phase 3 names are never read in production (no fallback).
    new_name_me = TestClient(app, base_url=BASE, cookies={"__Host-mb_session": session}).get("/api/auth/me").status_code
    old_name_me = TestClient(app, base_url=BASE, cookies={"mb_session": session}).get("/api/auth/me").status_code
    trusted = [wrong_password_with({"__Secure-mb_device": device}), wrong_password_with({"mb_device": device})]
    out = page.post("/api/auth/logout", headers=CSRF)
    print(json.dumps({"status": login.status_code, "set_cookie": login.headers.get_list("set-cookie"),
                      "hsts": login.headers.get("strict-transport-security"), "me": me.status_code,
                      "cache": me.headers.get("cache-control"), "clear": out.headers.get("clear-site-data"),
                      "new_name_me": new_name_me, "old_name_me": old_name_me, "trusted": trusted}))
"""


def production_check(tmp_path) -> dict:
    """Sign in, out and back with old cookie names on a real MEDIBYTES_ENV=production app (cookie names are fixed at
    start-up, so a separate process). Also used by test_phase2_auth."""
    backend = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL", "TEST_MIGRATION_DATABASE_URL")}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/prod.db", CLINICAL_PG_SCHEMA="0", MEDIBYTES_ENV="production",
               DEMO_SQLITE_OK="1", SESSION_SECRET="p" * 40, SYSTEM_LINK_SECRET="q" * 40, MIGRATION_DATABASE_URL="",
               UPLOADS_DIR=str(tmp_path / "uploads"), MEDIBYTES_BACKGROUND="0", CHECK_PASSWORD=PASSWORD,
               # the D-AZ-05 log stage (deadline today), so the check can still sign in with a password alone
               **{**PRODUCTION_SECURITY_ENV, "MFA_MODE": "log", "MFA_LOG_UNTIL": hospital_today().isoformat()})
    result = subprocess.run([sys.executable, "-c", PRODUCTION_CHECK], cwd=backend, env=env,
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_production_cookies_and_hsts_as_actually_sent(client, tmp_path):  # client: the tables _fresh_limits clears
    seen = production_check(tmp_path)
    assert seen["status"] == 200 and seen["me"] == 200
    assert not any(c.startswith(("mb_session=", "mb_device=")) for c in seen["set_cookie"])  # only the prefixed names
    session = next(c for c in seen["set_cookie"] if c.startswith("__Host-mb_session="))
    device = next(c for c in seen["set_cookie"] if c.startswith("__Secure-mb_device="))
    for cookie, path in ((session, "path=/;"), (device, "path=/api/auth/login;")):
        flags = cookie.lower()
        assert "httponly" in flags and "secure" in flags and "samesite=strict" in flags
        assert path in flags + ";" and "domain=" not in flags
    assert seen["hsts"] == "max-age=31536000"
    assert seen["cache"] == "no-store" and seen["clear"] == '"cache"'


def test_production_never_reads_the_old_cookie_names(client, tmp_path):
    seen = production_check(tmp_path)
    assert seen["new_name_me"] == 200 and seen["old_name_me"] == 401  # same signed value: only the new name counts
    assert seen["trusted"] == [True, False]  # the device cookie, likewise: trusted only under its new name


def test_outside_production_the_cookie_is_not_marked_secure(browser):
    response = sign_in(browser(), SENIOR)
    session = next(c for c in response.headers.get_list("set-cookie") if c.startswith("mb_session="))
    device = next(c for c in response.headers.get_list("set-cookie") if c.startswith("mb_device="))
    for cookie in (session, device):
        assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower() and "secure" not in cookie.lower()
    assert "Strict-Transport-Security" not in response.headers


def test_local_development_keeps_the_plain_cookie_names(tmp_path):
    # Browsers refuse prefixed cookies over http://localhost, so development keeps the original names.
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL", "TEST_MIGRATION_DATABASE_URL")}
    env.update(MEDIBYTES_ENV="development", DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/dev.db", CLINICAL_PG_SCHEMA="0")
    result = subprocess.run(
        [sys.executable, "-c", "from app.services import auth; print(auth.SESSION_COOKIE, auth.DEVICE_COOKIE, auth.SECURE_COOKIES)"],
        cwd=Path(__file__).resolve().parent.parent, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["mb_session", "mb_device", "False"]
