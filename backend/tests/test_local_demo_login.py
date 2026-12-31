"""Local demo sign-in: one click as Admin, Senior Doctor, Junior Doctor or Nurse, on a developer's own computer only.

Each ``demo()`` is a browser (own cookies) that reaches the backend like Vite's proxy does: from 127.0.0.1, addressed
to localhost, no proxy headers. The server must still decide for itself, on every call, so most tests change the
configuration or the request and expect "not available". The session it starts is the ordinary one, so the roles'
permissions and the patient-access rules are re-checked here with the same table the password sign-in uses.
"""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import local_demo, main as _main_module
from app.config import settings, startup_problems
from app.main import app
from app.routes import auth as _auth_routes
from app.services import auth, identity, login_limits

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .test_phase2_auth import CSRF, PASSWORD
from .test_phase3_patient_access import ROLE_ROUTES, world  # noqa: F401  (world is a fixture)

KEYS = {ADMIN: "admin", SENIOR: "senior", JUNIOR: "junior", NURSE: "nurse"}
LOCAL = {"base_url": "http://localhost:8000", "client": ("127.0.0.1", 50123)}


def configure(monkeypatch, **changes):
    """The server's configuration for this test, as the sign-in route and the identity middleware both read it."""
    values = {"medibytes_env": "development", "local_demo_login": True, **changes}
    config = dataclasses.replace(settings, **values)
    monkeypatch.setattr(_auth_routes, "settings", config)
    monkeypatch.setattr(_main_module, "settings", config)  # the middleware: X-User-Id is honoured only when env is "test"
    return config


@pytest.fixture()
def demo(client, monkeypatch):
    """A browser on localhost with local demo sign-in switched on (development, flag set, local database)."""
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    configure(monkeypatch)
    return lambda **kw: TestClient(app, **{**LOCAL, **kw})


def choose(page, role, **kw):
    return page.post("/api/auth/demo", json={"role": role}, headers=CSRF, **kw)


def me(page):
    return page.get("/api/auth/me")


# ------------------------------------------------------------------ 1-3: it works, switches and survives a refresh
@pytest.mark.parametrize("role, user_id", [(key, user_id) for user_id, key in KEYS.items()])
def test_each_of_the_four_roles_gets_a_session(demo, role, user_id):
    page = demo()
    assert page.get("/api/auth/demo").json()["enabled"] is True
    answer = choose(page, role)
    assert answer.status_code == 200, answer.text
    assert answer.json()["user"]["id"] == user_id
    assert me(page).json()["user"]["id"] == user_id


def test_the_server_lists_exactly_the_four_roles(demo):
    listed = demo().get("/api/auth/demo").json()
    assert [r["key"] for r in listed["roles"]] == ["admin", "senior", "junior", "nurse"]
    assert {r["user_id"] for r in listed["roles"]} == {ADMIN, SENIOR, JUNIOR, NURSE}


def test_switching_role_changes_who_is_signed_in_and_ends_the_old_session(demo):
    page = demo()
    choose(page, "admin")
    old_cookie = dict(page.cookies)
    assert me(page).json()["user"]["id"] == ADMIN
    choose(page, "nurse")
    assert me(page).json()["user"]["id"] == NURSE
    # the first session was revoked, not just replaced in this browser: a copy of its cookie is refused
    assert me(demo(cookies=old_cookie)).status_code == 401


def test_a_refresh_keeps_the_demo_session(demo):
    page = demo()
    choose(page, "junior")
    reloaded = demo(cookies=dict(page.cookies))  # a new page load sends the same cookie
    assert me(reloaded).json()["user"]["id"] == JUNIOR
    assert reloaded.get("/api/meta").status_code == 200


def test_signing_out_ends_the_demo_session(demo):
    page = demo()
    choose(page, "senior")
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert me(page).status_code == 401


# ------------------------------------------------------------------ 4-5: the browser cannot choose anything else
@pytest.mark.parametrize("role", ["superadmin", "u_meera", "doctor", "senior_doctor", "ADMIN", "", None, 1, ["admin"]])
def test_an_unsupported_role_is_refused_and_nobody_is_signed_in(demo, role):
    page = demo()
    assert choose(page, role).status_code == 422
    assert me(page).status_code == 401


def test_a_missing_role_is_refused(demo):
    assert demo().post("/api/auth/demo", json={}, headers=CSRF).status_code == 422


def test_a_browser_cannot_become_another_role_by_naming_one(demo):
    page = demo()
    choose(page, "nurse")
    # a header, a query parameter, or extra body fields never change who the server says is signed in
    assert page.get("/api/auth/me", headers={"X-User-Id": ADMIN}).json()["user"]["id"] == NURSE
    assert page.get("/api/auth/me?role=admin&user_id=" + ADMIN).json()["user"]["id"] == NURSE
    body = {"role": "nurse", "user_id": ADMIN, "user": ADMIN, "backend_role": "doctor"}
    assert page.post("/api/auth/demo", json=body, headers=CSRF).status_code == 422  # extra fields refused (ASVS 8.2.3)
    assert page.get("/api/auth/me").json()["user"]["id"] == NURSE
    assert page.get("/api/audit", headers={"X-User-Id": ADMIN}).status_code == 403  # still only a nurse


def test_x_user_id_alone_never_signs_anyone_in_while_demo_is_on(demo):
    page = demo()
    assert page.get("/api/meta", headers={"X-User-Id": ADMIN}).status_code == 401


def test_a_tampered_cookie_is_refused(demo):
    page = demo()
    choose(page, "admin")
    cookie = page.cookies.get("mb_session")
    assert me(demo(cookies={"mb_session": cookie[:-3] + ("AAA" if cookie[-3:] != "AAA" else "BBB")})).status_code == 401


def test_the_choice_needs_the_csrf_header_like_every_other_write(demo):
    assert demo().post("/api/auth/demo", json={"role": "admin"}).status_code == 403


# ------------------------------------------------------------------ 6-7: not available outside local development
@pytest.mark.parametrize("env", ["production", "", "test", "staging", "Production ", "dev"])
def test_it_is_refused_unless_the_server_says_development(client, monkeypatch, env):
    configure(monkeypatch, medibytes_env=env)
    page = TestClient(app, **LOCAL)
    assert page.get("/api/auth/demo").json() == {"enabled": False}
    assert choose(page, "admin").status_code == 403
    assert me(page).status_code == 401


def test_it_is_refused_when_the_flag_is_not_set(client, monkeypatch):
    configure(monkeypatch, local_demo_login=False)
    page = TestClient(app, **LOCAL)
    assert page.get("/api/auth/demo").json() == {"enabled": False}
    assert choose(page, "senior").status_code == 403


@pytest.mark.parametrize("url", ["postgresql+psycopg://u:p@db.example.com:5432/x", "postgresql+psycopg://u:p@10.0.0.7/x"])
def test_it_is_refused_when_the_database_is_not_on_this_computer(client, monkeypatch, url):
    configure(monkeypatch, database_url=url)
    assert choose(TestClient(app, **LOCAL), "admin").status_code == 403


@pytest.mark.parametrize("name", ["RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID", "NETLIFY", "VERCEL", "K_SERVICE"])
def test_it_is_refused_on_a_hosting_platform_even_with_every_flag_set(demo, monkeypatch, name):
    monkeypatch.setenv(name, "x")
    page = demo()
    assert page.get("/api/auth/demo").json() == {"enabled": False}
    assert choose(page, "admin").status_code == 403


@pytest.mark.parametrize("kwargs", [
    {"headers": {"X-Forwarded-For": "203.0.113.9"}},
    {"headers": {"X-Forwarded-Host": "hms.example.com"}},
    {"headers": {"Forwarded": "for=203.0.113.9"}},
    {"headers": {"Host": "hms.example.com"}},
    {"headers": {"Host": "localhost.evil.example"}},
    {"client": ("203.0.113.9", 4000)},
    {"client": ("10.0.0.5", 4000)},
])
def test_it_is_refused_for_a_request_that_is_not_plainly_from_this_computer(demo, kwargs):
    page = demo(**{k: v for k, v in kwargs.items() if k == "client"})
    headers = {**CSRF, **kwargs.get("headers", {})}
    assert page.post("/api/auth/demo", json={"role": "admin"}, headers=headers).status_code == 403
    assert page.get("/api/auth/demo", headers=kwargs.get("headers", {})).json() == {"enabled": False}
    assert me(page).status_code == 401


def test_the_refusal_does_not_say_why(demo, monkeypatch):
    configure(monkeypatch, medibytes_env="production")
    answer = choose(demo(), "admin")
    assert answer.json() == {"detail": "Local demo sign-in is not available"}


def test_a_changed_account_role_is_refused(demo, monkeypatch):
    monkeypatch.setitem(local_demo.ROLES, "nurse", (NURSE, "Nurse", "doctor"))  # the table and the account disagree
    assert choose(demo(), "nurse").status_code == 403


def test_the_start_up_checks_still_refuse_test_mode_outside_the_tests(monkeypatch):
    config = dataclasses.replace(settings, medibytes_env="test", local_demo_login=True)
    assert any("automated tests only" in p for p in startup_problems(config, under_pytest=False))


def test_the_environment_check_names_a_reason_for_the_log(monkeypatch):
    prod = dataclasses.replace(settings, medibytes_env="production", local_demo_login=True)
    assert "development" in local_demo.environment_problem(prod, {})
    off = dataclasses.replace(settings, medibytes_env="development", local_demo_login=False)
    assert "LOCAL_DEMO_LOGIN" in local_demo.environment_problem(off, {})
    on = dataclasses.replace(settings, medibytes_env="development", local_demo_login=True, database_url="sqlite:///x.db", migration_database_url="")
    assert local_demo.environment_problem(on, {}) is None
    assert "hosted" in local_demo.environment_problem(on, {"RAILWAY_SERVICE_ID": "abc"})


# ------------------------------------------------------------------ 8: the password sign-in is untouched
def test_the_password_sign_in_still_works_with_demo_off(client, monkeypatch):
    from app.db import SessionLocal

    login_limits.reset()
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, PASSWORD)
    page = TestClient(app)  # the harness's own configuration: test mode, flag off
    assert page.get("/api/auth/demo").json() == {"enabled": False}
    answer = page.post("/api/auth/login", json={"username": SENIOR, "password": PASSWORD}, headers=CSRF)
    assert answer.status_code == 200 and answer.json()["user"]["id"] == SENIOR
    assert me(page).json()["user"]["id"] == SENIOR
    bad = page.post("/api/auth/login", json={"username": SENIOR, "password": "wrong-password-123"}, headers=CSRF)
    assert bad.status_code == 401
    login_limits.reset()


def test_the_password_sign_in_still_works_while_demo_is_on(demo):
    from app.db import SessionLocal

    login_limits.reset()
    with SessionLocal() as db:
        auth.set_password(db, JUNIOR, PASSWORD)
    page = demo()
    assert page.post("/api/auth/login", json={"username": JUNIOR, "password": PASSWORD}, headers=CSRF).status_code == 200
    assert me(page).json()["user"]["id"] == JUNIOR
    login_limits.reset()


# ------------------------------------------------------------------ 9: every existing rule still applies to a demo session
@pytest.mark.parametrize("who, method, path, foreign, own", ROLE_ROUTES,
                         ids=[f"{KEYS[r[0]]}-{r[1]}-{r[2].split('/api/')[1]}" for r in ROLE_ROUTES])
def test_a_demo_session_gets_the_same_permissions_and_patient_404s_as_a_password_one(world, demo, who, method, path, foreign, own):
    bodies = {"/dismiss": {"category": "false_positive", "reason": "Not relevant to this patient"}}
    body = next((v for k, v in bodies.items() if path.endswith(k)), {} if method == "POST" else None)
    page = demo()
    choose(page, KEYS[who])
    # Ravi open, as a browser sends it: clinical mode has no default patient (AZ-12), as in conftest's shared client.
    response = page.request(method, path, json=body, headers={**CSRF, "X-Patient-Id": identity.DEFAULT_PATIENT_ID})
    assert response.status_code == foreign, (response.status_code, response.text)
    response = page.request(method, path, json=body, headers={**CSRF, **world.as_b})
    assert response.status_code == own, (response.status_code, response.text)


@pytest.mark.parametrize("who, method, path, status", [
    (NURSE, "POST", "/api/demo/reset?mode=start", 403),
    (JUNIOR, "POST", "/api/demo/reset?mode=start", 403),
    (SENIOR, "POST", "/api/demo/reset?mode=start", 403),
    (NURSE, "GET", "/api/audit", 403),
    (ADMIN, "GET", "/api/my-work", 403),
    (SENIOR, "GET", "/api/my-work", 200),
    (NURSE, "GET", "/api/my-work", 200),
    (ADMIN, "GET", "/api/audit", 200),
])
def test_a_demo_session_is_held_to_each_roles_permissions(demo, who, method, path, status):
    page = demo()
    choose(page, KEYS[who])
    assert page.request(method, path, headers=CSRF).status_code == status


def test_signing_in_and_out_as_a_demo_role_is_audited_like_any_sign_in(demo):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import AuditEntry

    page = demo()
    choose(page, "admin")
    choose(page, "nurse")
    with SessionLocal() as db:
        rows = db.execute(select(AuditEntry.action, AuditEntry.entity_id).where(AuditEntry.entity_type == "user")
                          .order_by(AuditEntry.seq.desc()).limit(3)).all()
    assert [tuple(r) for r in rows] == [("sign_in", NURSE), ("sign_out", ADMIN), ("sign_in", ADMIN)]


# ------------------------------------------------------------------ the demo adds no password and revives no account
def test_demo_sign_in_sets_no_password_so_the_password_screen_still_refuses_the_account(demo):
    from app.db import SessionLocal
    from app.models import StaffUser

    login_limits.reset()
    with SessionLocal() as db:  # a shared (PostgreSQL) test database may hold a password set by an earlier test
        db.get(StaffUser, NURSE).password_hash = None
        db.commit()
    page = demo()
    choose(page, "nurse")
    with SessionLocal() as db:
        assert db.get(StaffUser, NURSE).password_hash in (None, "")
    for guess in ("", "x", PASSWORD):
        assert page.post("/api/auth/login", json={"username": NURSE, "password": guess or "x"}, headers=CSRF).status_code == 401
    login_limits.reset()


def test_a_deactivated_account_is_not_revived_by_the_demo(demo):
    from app.db import SessionLocal
    from app.models import StaffUser

    with SessionLocal() as db:
        auth.set_password(db, JUNIOR, PASSWORD)
        db.get(StaffUser, JUNIOR).is_active = False
        db.commit()
    try:
        page = demo()
        choose(page, "junior")
        assert me(page).status_code == 401
        with SessionLocal() as db:
            assert db.get(StaffUser, JUNIOR).is_active is False
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, JUNIOR).is_active = True
            db.commit()
        from app.services import identity

        identity.load_database_users()  # clinical mode: the directory follows the users table (AZ-17)
