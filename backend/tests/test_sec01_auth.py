"""SEC-01, SEC-02, SEC-05 (authentication part) and SEC-10: sign-in, sessions, no default Admin, every API
route behind a session, background jobs as the scheduler, and the progress-report writer rule."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import textwrap
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import background, clock
from app.db import SessionLocal
from app.main import PUBLIC_API, SYSTEM_KEY_API, app
from app.models import AuditEntry, TimelineEvent, UserAccount, UserSession
from app.scripts import users as users_cli
from app.services import auth, identity, progress

from .helpers import CLIENT_HEADERS, NO_SESSION, SYSTEM_HEADERS, FakeMediBytesHTTP, as_user, snapshot
from .test_progress_notes import _record

PASSWORD = "correct horse battery staple"
BACKEND = Path(__file__).resolve().parents[1]


def _cli(*argv, password=PASSWORD, repeat=None):
    answers = iter([password, password if repeat is None else repeat])
    out: list[str] = []
    users_cli.run(list(argv), prompt=lambda _label: next(answers), out=out.append)
    return out


@pytest.fixture()
def account(client):
    username = f"nurse.{os.urandom(3).hex()}"
    out = _cli("add", username, "Nurse Test Account", "nurse")
    assert PASSWORD not in "\n".join(out)
    yield username
    # Accounts outlive a demo reset, so remove this one (and its sessions) for the tests that follow.
    with SessionLocal() as db:
        row = db.scalar(select(UserAccount).where(UserAccount.username == username))
        auth.end_all_sessions(db, row.id)
        db.delete(row)
        db.commit()


def _browser():
    """A fresh browser: no cookie, only the app's CSRF header."""
    return TestClient(app, headers=CLIENT_HEADERS)


def _login(browser, username, password=PASSWORD):
    return browser.post("/api/auth/login", json={"username": username, "password": password})


# ---------- every route needs a session (SEC-01, SEC-05 authentication) ----------

def _api_routes():
    # From the OpenAPI schema: it lists every operation whether FastAPI keeps included routers flat
    # (0.115) or nested (later versions); no route here sets include_in_schema=False.
    for path, operations in app.openapi()["paths"].items():
        if path.startswith("/api/") and path not in PUBLIC_API and not path.startswith(SYSTEM_KEY_API):
            for method in sorted(operations):
                yield method.upper(), path.replace("{", "").replace("}", "")


def test_every_api_route_without_a_session_is_401_and_changes_nothing(client):
    routes = list(_api_routes())
    assert len(routes) >= 100
    before = snapshot()
    for method, path in routes:
        response = client.request(method, path, headers=NO_SESSION)
        assert response.status_code == 401, (method, path, response.status_code)
        assert response.json() == {"detail": "Sign in required."}
    assert snapshot() == before


def test_public_paths_and_the_system_link_need_no_session(client):
    assert client.get("/api/health", headers=NO_SESSION).status_code == 200
    body = {"system": "demo-hms", "bundle": {"resourceType": "Patient"}}
    # Judged on its body (400), not refused for want of a session; without its key it is still refused.
    assert client.post("/api/ingest/fhir", json=body, headers={**NO_SESSION, **SYSTEM_HEADERS}).status_code == 400
    assert client.post("/api/ingest/fhir", json=body, headers=NO_SESSION).status_code == 403


def test_a_made_up_or_forged_cookie_is_refused(client):
    for cookie in ("mb_session=nope", "mb_session=" + "x" * 500, "mb_session=" + auth._token_hash("test-only-session-u_meera")):
        assert client.get("/api/meta", headers={"Cookie": cookie}).status_code == 401


# ---------- no default Admin (SEC-02) ----------

def test_there_is_no_default_user():
    tokens = identity.set_context(None, None)
    try:
        with pytest.raises(Exception) as refused:
            identity.acting_user()
        assert refused.value.status_code == 401
    finally:
        identity.reset_context(tokens)
    assert not hasattr(identity, "DEFAULT_USER_ID")


# ---------- password sign-in, cookie, logout ----------

def test_password_sign_in_sets_a_hardened_cookie_and_logout_ends_it(account):
    browser = _browser()
    response = _login(browser, account.upper())  # usernames are not case-sensitive
    assert response.status_code == 200, response.text
    assert response.json()["user"]["role"] == "nurse"
    assert response.json()["allowed_actions"] == ["transcribe_voice", "work_task"]
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api" in cookie and "max-age=28800" in cookie
    assert "secure" not in cookie  # development; production is covered below
    token = browser.cookies.get(auth.COOKIE)
    assert browser.get("/api/auth/me").json()["user"]["name"] == "Nurse Test Account"
    assert browser.get("/api/meta").json()["user"]["role"] == "nurse"
    # Only the token's hash is stored.
    with SessionLocal() as db:
        assert db.get(UserSession, token) is None
        assert db.get(UserSession, auth._token_hash(token)) is not None
    assert browser.post("/api/auth/logout").status_code == 200
    assert browser.get("/api/auth/me", headers={"Cookie": f"mb_session={token}"}).status_code == 401


def test_wrong_password_unknown_user_and_disabled_account_look_the_same(client, account):
    browser = _browser()
    wrong = _login(browser, account, "not the password at all")
    unknown = _login(browser, "nobody.here", PASSWORD)
    _cli("disable", account)
    disabled = _login(browser, account)
    for response in (wrong, unknown, disabled):
        assert response.status_code == 401
        assert response.json() == {"detail": "Username or password is incorrect."}
        assert "set-cookie" not in response.headers
    _cli("enable", account)
    assert _login(browser, account).status_code == 200


def test_demo_accounts_have_no_password(client):
    for user_id in ("u_meera", "u_arjun", "u_kiran", "u_anita"):
        assert _login(_browser(), user_id, PASSWORD).status_code == 401
    with SessionLocal() as db:
        assert all(db.get(UserAccount, user_id).password_hash is None for user_id in identity.DIRECTORY)


def test_a_new_session_id_at_every_sign_in(account):
    browser = _browser()
    _login(browser, account)
    first = browser.cookies.get(auth.COOKIE)
    _login(browser, account)
    second = browser.cookies.get(auth.COOKIE)
    assert first != second
    assert browser.get("/api/meta", headers={"Cookie": f"mb_session={first}"}).status_code == 401
    assert browser.get("/api/meta", headers={"Cookie": f"mb_session={second}"}).status_code == 200


@pytest.mark.parametrize("field, age", [("expires_at", timedelta(seconds=1)), ("last_seen_at", timedelta(minutes=30))])
def test_sessions_end_after_8_hours_or_30_idle_minutes(account, field, age):
    browser = _browser()
    _login(browser, account)
    token = browser.cookies.get(auth.COOKIE)
    assert browser.get("/api/meta").status_code == 200
    with SessionLocal() as db:
        row = db.get(UserSession, auth._token_hash(token))
        now = clock.real_utcnow()
        if field == "expires_at":
            assert row.expires_at - row.created_at == timedelta(hours=8)
            row.expires_at = now - age
        else:
            row.last_seen_at = now - age
        db.commit()
    assert browser.get("/api/meta").status_code == 401
    with SessionLocal() as db:
        assert db.get(UserSession, auth._token_hash(token)) is None


def test_login_keeps_the_csrf_checks(account):
    raw = TestClient(app)
    body = {"username": account, "password": PASSWORD}
    assert raw.post("/api/auth/login", json=body).status_code == 403  # no X-MediBytes-Client
    assert raw.post("/api/auth/login", json=body, headers={**CLIENT_HEADERS, "Origin": "https://evil.example"}).status_code == 403
    assert raw.post("/api/auth/login", json=body, headers={**CLIENT_HEADERS, "Origin": "http://localhost:5173"}).status_code == 200


def test_login_attempts_are_recorded_without_the_password(account, caplog):
    browser = _browser()
    with caplog.at_level(logging.INFO, logger="medibytes.auth"):
        _login(browser, account, "a wrong password 123")
        _login(browser, "typed-a-password-here", PASSWORD)
        _login(browser, account)
    with SessionLocal() as db:
        rows = db.scalars(select(AuditEntry).where(AuditEntry.entity_type == "user")
                          .where(AuditEntry.action.in_(["login_failed", "login_succeeded"]))).all()
    text = caplog.text + repr([(r.action, r.entity_id, r.actor_name, r.meta) for r in rows])
    assert [r.action for r in rows][-3:] == ["login_failed", "login_failed", "login_succeeded"]
    assert "(unknown user)" in text
    for secret in (PASSWORD, "a wrong password 123", "typed-a-password-here"):
        assert secret not in text


# ---------- SEC-13: failed sign-ins are throttled, never locked ----------

@pytest.fixture(autouse=True)
def _fresh_throttle():
    auth.LOGIN_THROTTLE.reset()
    yield
    auth.LOGIN_THROTTLE.reset()


def _clock(monkeypatch, start=1000.0):
    now = {"t": start}
    monkeypatch.setattr(auth.LoginThrottle, "_now", staticmethod(lambda: now["t"]))
    return now


def test_five_failures_pause_sign_in_then_it_recovers(account, monkeypatch):
    now = _clock(monkeypatch)
    browser = _browser()
    for _ in range(5):
        assert _login(browser, account, "wrong password guess").status_code == 401
    paused = _login(browser, account)  # even the right password waits
    assert paused.status_code == 429
    assert paused.json() == {"detail": "Too many sign-in attempts. Wait a few minutes and try again."}
    assert 1 <= int(paused.headers["retry-after"]) <= 15 * 60 + 1
    assert "set-cookie" not in paused.headers
    now["t"] += 15 * 60  # the window passes: no permanent lock
    assert _login(browser, account).status_code == 200


def test_an_unknown_username_is_paused_the_same_way(client, monkeypatch):
    _clock(monkeypatch)
    browser = _browser()
    answers = [_login(browser, "nobody.at.all", PASSWORD) for _ in range(6)]
    assert [a.status_code for a in answers] == [401] * 5 + [429]
    assert answers[-1].json()["detail"] == "Too many sign-in attempts. Wait a few minutes and try again."


def test_a_success_clears_the_count_and_other_users_are_not_paused(account, monkeypatch):
    _clock(monkeypatch)
    browser = _browser()
    for _ in range(4):
        _login(browser, account, "wrong password guess")
    assert _login(browser, account).status_code == 200
    for _ in range(4):
        assert _login(browser, account, "wrong password guess").status_code == 401
    for _ in range(5):
        _login(browser, "someone.else", PASSWORD)
    assert _login(browser, "someone.else", PASSWORD).status_code == 429
    assert _login(browser, account).status_code == 200  # a different username from the same address


def test_limits_are_per_address_and_capped_per_address(monkeypatch):
    now = _clock(monkeypatch)
    throttle = auth.LoginThrottle()
    for _ in range(5):
        throttle.failed("10.0.0.1", "kiran")
    assert throttle.retry_after("10.0.0.1", "kiran") > 0
    assert throttle.retry_after("10.0.0.2", "kiran") == 0  # no cross-address lock on the account
    for i in range(throttle.PER_ADDRESS - 5):
        throttle.failed("10.0.0.1", f"user{i}")
    assert throttle.retry_after("10.0.0.1", "anyone.new") > 0  # one address guessing many usernames
    now["t"] += throttle.WINDOW
    assert throttle.retry_after("10.0.0.1", "anyone.new") == 0 and throttle.retry_after("10.0.0.1", "kiran") == 0


def test_oversized_credentials_are_refused_before_hashing(client):
    response = _browser().post("/api/auth/login", json={"username": "u", "password": "x" * 10_000})
    assert response.status_code == 422


# ---------- operator CLI ----------

def test_cli_rules_and_sign_out_everywhere(account):
    with pytest.raises(ValueError):
        _cli("add", "short.pass", "Someone", "nurse", password="tooshort")
    with pytest.raises(ValueError):
        _cli("add", "mismatch", "Someone", "nurse", repeat="something else entirely")
    with pytest.raises(ValueError):
        _cli("add", account, "Duplicate", "nurse")
    with pytest.raises(SystemExit):
        _cli("add", "bad.role", "Someone", "admin")
    browser = _browser()
    _login(browser, account)
    assert browser.get("/api/meta").status_code == 200
    _cli("set-password", account, password="a brand new passphrase")
    assert browser.get("/api/meta").status_code == 401
    assert _login(browser, account).status_code == 401
    assert _login(browser, account, "a brand new passphrase").status_code == 200
    _cli("disable", account)
    assert browser.get("/api/meta").status_code == 401
    listing = "\n".join(_cli("list"))
    assert f"{account}\tnurse\tdisabled" in listing and "a brand new passphrase" not in listing


# ---------- demo sign-in (development with MEDIBYTES_DEMO only) ----------

def test_demo_sign_in_lists_and_signs_in_the_demo_staff(client):
    browser = _browser()
    ids = [u["id"] for u in browser.get("/api/auth/demo-users").json()["users"]]
    assert ids == ["u_meera", "u_arjun", "u_kiran", "u_anita"]
    assert browser.post("/api/auth/demo-login", json={"user_id": "u_kiran"}).status_code == 200
    assert browser.get("/api/meta").json()["user"]["role"] == "junior_doctor"
    for user_id in ("u_nobody", "sys_hms", "sys_scheduler"):
        assert _browser().post("/api/auth/demo-login", json={"user_id": user_id}).status_code == 401


PRODUCTION_PROBE = textwrap.dedent("""
    import asyncio, os, sys
    from fastapi.testclient import TestClient
    from app.main import app, lifespan
    from app.config import settings
    from app.services import auth
    paths = set(app.openapi()["paths"])
    assert "/api/auth/login" in paths and "/api/auth/me" in paths
    assert settings.production and not settings.demo_login
    assert "/api/auth/demo-login" not in paths and "/api/auth/demo-users" not in paths
    assert auth.cookie_options()["secure"] is True
    with TestClient(app, headers={"X-MediBytes-Client": "web"}) as c:
        assert c.post("/api/auth/demo-login", json={"user_id": "u_meera"}).status_code in (404, 405)  # no such route
        assert c.get("/api/users").status_code == 401
    from app.db import SessionLocal
    from app.models import UserAccount
    with SessionLocal() as db:
        assert db.query(UserAccount).count() == 0, "production seeded accounts"
    print("production-ok")
""")


def _probe(tmp_path, env_overrides, code):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIBYTES_")}
    tmp_path.mkdir(parents=True, exist_ok=True)
    # Every setting the probe depends on is set explicitly (an empty value too), so a local .env cannot
    # change it; nothing here contacts an outside service.
    env.update({"DATABASE_URL": f"sqlite:///{(tmp_path / 'p.db').as_posix()}", "UPLOADS_DIR": str(tmp_path / "up"),
                "MEDIBYTES_BACKGROUND": "0", "LLM_MODE": "cached", "OPENAI_API_KEY": "", "HF_TOKEN": "",
                "MEDIBYTES_BASE_URL": "http://127.0.0.1:9", "MEDIBYTES_ALLOWED_ORIGINS": "", "PYTHONDONTWRITEBYTECODE": "1"})
    env.update(env_overrides)
    return subprocess.run([sys.executable, "-c", code],
                          cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)


def test_production_has_no_demo_sign_in_no_demo_accounts_and_a_secure_cookie(tmp_path):
    # MEDIBYTES_ENV unset means production; set to anything but "development" too.
    for value in ("", "production", "Prod"):
        result = _probe(tmp_path / (value or "unset"), {"MEDIBYTES_ENV": value, "MEDIBYTES_DEMO": ""}, PRODUCTION_PROBE)
        assert "production-ok" in result.stdout, result.stderr[-2000:]


def test_production_refuses_to_start_in_demo_mode(tmp_path):
    code = textwrap.dedent("""
        from fastapi.testclient import TestClient
        from app.main import app
        try:
            with TestClient(app):
                pass
        except RuntimeError as exc:
            print("refused:", "MEDIBYTES_ENV" in str(exc))
    """)
    result = _probe(tmp_path, {"MEDIBYTES_ENV": "production", "MEDIBYTES_DEMO": "1"}, code)
    assert "refused: True" in result.stdout, result.stderr[-2000:]


# ---------- background jobs act as the scheduler ----------

def test_background_jobs_act_as_the_scheduler_never_a_person(monkeypatch):
    seen = []
    monkeypatch.setitem(background.JOBS, "probe", background.Job("probe", lambda db: seen.append(identity.acting_user()), 60))
    tokens = identity.set_context(None, None)  # a job thread starts with nobody signed in
    try:
        background.run_job("probe")
    finally:
        identity.reset_context(tokens)
    assert seen == [identity.SCHEDULER]
    assert identity.SCHEDULER.id not in identity.DIRECTORY and identity.SCHEDULER.id not in identity.SYSTEM_ACTORS
    assert not any(identity.can(action, identity.SCHEDULER) for action in identity.PERMISSIONS)


def test_a_job_that_names_no_actor_is_recorded_as_the_scheduler(client, monkeypatch):
    from app.services.timeline import add_audit

    monkeypatch.setitem(background.JOBS, "probe", background.Job(
        "probe", lambda db: add_audit(db, "probe_job", "task", "probe-1", actor_type="system"), 60))
    tokens = identity.set_context(None, None)  # a job thread starts with nobody signed in
    try:
        background.run_job("probe")
        background.run_job("task-escalation")  # a real job runs as the scheduler too, without a person
    finally:
        identity.reset_context(tokens)
    with SessionLocal() as db:
        entry = db.scalar(select(AuditEntry).where(AuditEntry.action == "probe_job"))
    assert entry.actor_name == "MediBytes scheduler"


# ---------- permissions unchanged (no new clinical rights) ----------

def test_clinical_permissions_and_writers_are_unchanged():
    assert identity.PERMISSIONS == {
        "consent": {"doctor"}, "edit_draft": {"doctor"}, "approve_draft": {"doctor"}, "reject_draft": {"doctor"},
        "verify_allergy": {"doctor"}, "accept_tasks": {"doctor"}, "clinical_draft": {"doctor"},
        "transcribe_voice": {"doctor", "senior_doctor", "junior_doctor", "nurse"}, "discharge_draft": {"doctor"},
        "review_lab": {"doctor"}, "run_rules": {"doctor"}, "acknowledge_alert": {"doctor"}, "dismiss_alert": {"doctor"},
        "reconcile": {"doctor"}, "manage_task": {"doctor"},
        "work_task": {"doctor", "senior_doctor", "junior_doctor", "nurse"}, "upload_document": {"doctor"},
        "confirm_document": {"doctor"}, "send_request": {"doctor"}, "records_request": {"doctor"},
        "revenue_work": {"doctor"}, "order_medicine": {"doctor"}, "give_medicine": {"doctor"},
        "resolve_discrepancy": {"doctor"}, "record_reading": {"doctor"}, "ingest": {"integration"},
        "buy_credits": {"doctor"}, "register_patient": {"doctor"}, "refer": {"doctor", "senior_doctor"},
        "discharge_report": {"doctor", "senior_doctor", "junior_doctor"},
    }
    assert progress.WRITERS == {"doctor": {"doctor", "senior_doctor", "junior_doctor"}, "nurse": {"doctor", "nurse"}}


# ---------- SEC-10: the stored progress report follows the writer rule ----------

REPORT_RULE = {
    "doctor": {"u_meera", "u_arjun", "u_kiran"},
    "nurse": {"u_meera", "u_anita"},
    None: {"u_meera"},
}


@pytest.mark.parametrize("role", ["doctor", "nurse", None])
def test_progress_report_only_by_writers_of_every_table_in_it(client, monkeypatch, role):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    _record(client, fake)
    _record(client, fake, headers=as_user("u_anita"), texts=("Vitals stable",))
    url = "/api/progress-notes/report" + (f"?role={role}" if role else "")

    def reports():
        with SessionLocal() as db:
            return db.scalar(select(func.count()).select_from(TimelineEvent).where(TimelineEvent.type == progress.REPORT_TYPE))

    for user_id in ("u_arjun", "u_kiran", "u_anita", "u_meera"):
        before, count = snapshot(), reports()
        response = client.post(url, headers=as_user(user_id))
        if user_id in REPORT_RULE[role]:
            assert response.status_code == 200, (user_id, response.text)
            assert reports() == count + 1
        else:
            assert response.status_code == 403, (user_id, response.text)
            assert snapshot() == before
    assert client.post(url, headers=NO_SESSION).status_code == 401
