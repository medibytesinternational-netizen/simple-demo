"""Authentication Phase 3 (B and A): a role change ends the person's sessions at once, on every worker, and the
"Your sessions" panel lets people see and end their own other sessions.

Roles in force come from the users table in clinical mode (TEST_CLINICAL_SCHEMA=1) and from the list in code
otherwise, so some tests run in only one of the two modes. Test passwords are labelled test values."""

from __future__ import annotations

import base64
import dataclasses
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.config import settings
from app.db import SessionLocal
from app.errors import UserFacingError
from app.main import app
from app.models import AuditEntry, StaffUser, UserSession
from app.services import auth, identity, login_limits, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR

PASSWORD = "test-only-password-1"
CSRF = {"X-Requested-With": "MediBytes"}
BACKEND = Path(__file__).resolve().parents[1]

clinical_only = pytest.mark.skipif(not settings.clinical_pg_schema, reason="roles come from the users table only in clinical mode")
code_roles_only = pytest.mark.skipif(settings.clinical_pg_schema, reason="roles come from the list in code only outside clinical mode")


@pytest.fixture(autouse=True)
def _fresh(client):
    login_limits.reset()
    security_events.reset()
    yield
    login_limits.reset()


@pytest.fixture()
def browser(client):
    with SessionLocal() as db:
        for user_id in (ADMIN, SENIOR, JUNIOR, NURSE):
            auth.set_password(db, user_id, PASSWORD)
    return lambda: TestClient(app)


@pytest.fixture()
def events():
    lines: list[str] = []

    class Grab(__import__("logging").Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [json.loads(line) for line in lines]
    security_events.log.removeHandler(handler)


def signed_in(browser, user_id) -> TestClient:
    page = browser()
    response = page.post("/api/auth/login", json={"username": user_id, "password": PASSWORD}, headers=CSRF)
    assert response.status_code == 200 and "user" in response.json(), response.text
    return remember_sid(page)


def remember_sid(page) -> TestClient:
    """Keep the session id from the signed cookie now: the cookie is removed once the session ends."""
    data = page.cookies.get("mb_session").split(".")[0]
    page.mb_sid = json.loads(base64.b64decode(data + "=" * (-len(data) % 4)))["sid"]
    return page


def reauth(page):
    assert page.post("/api/auth/reauth", json={"password": PASSWORD}, headers=CSRF).status_code == 200


def sid(page) -> str:
    """The session id that was in the signed session cookie at sign-in (only the test reads it, to check nothing
    leaks it)."""
    return page.mb_sid


def row_of(page) -> UserSession:
    with SessionLocal() as db:
        return db.get(UserSession, auth._id_hash(sid(page)))


def works(page) -> bool:
    return page.get("/api/auth/me").status_code == 200


def audit(action: str) -> list[AuditEntry]:
    with SessionLocal() as db:
        return db.query(AuditEntry).filter(AuditEntry.action == action).all()


def no_secret_in_audit(*pages) -> None:
    """No session id, its hash or a panel handle appears in any audit entry."""
    with SessionLocal() as db:
        text = json.dumps([[e.action, e.before, e.after, e.meta] for e in db.query(AuditEntry).all()], default=str)
    for page in pages:
        hashed = auth._id_hash(sid(page))
        for secret in (sid(page), hashed.hex(), auth._handle(hashed)):
            assert secret not in text


# ---------- B: a role change ends sessions ----------

def test_a_session_records_its_role_and_how_it_was_signed_into(browser):
    row = row_of(signed_in(browser, SENIOR))
    assert (row.role, row.auth_method) == ("senior_doctor", "password")


@code_roles_only
def test_a_role_changed_in_code_ends_every_session_at_its_next_request(browser, monkeypatch, events):
    first, second = signed_in(browser, JUNIOR), signed_in(browser, JUNIOR)
    other = signed_in(browser, SENIOR)
    monkeypatch.setitem(identity.DIRECTORY, JUNIOR, dataclasses.replace(identity.DIRECTORY[JUNIOR], role="nurse"))
    assert not works(first) and not works(second)  # both, though only the first made a request first
    assert works(other)
    for page in (first, second):
        row = row_of(page)
        assert row.revoked_reason == "role_change" and row.revoked_at is not None
    [entry] = audit("sessions_revoked_role_change")
    assert entry.entity_id == JUNIOR and entry.meta["sessions"] == 2
    assert (entry.meta["role_granted"], entry.meta["role_now"]) == ("junior_doctor", "nurse")
    assert [e["account"] for e in events() if e["event"] == "sessions_revoked_role_change"] == [JUNIOR]
    fresh = signed_in(browser, JUNIOR)  # a new sign-in gets the role in force
    assert fresh.get("/api/auth/me").json()["user"]["role"] == "nurse" and row_of(fresh).role == "nurse"
    no_secret_in_audit(first, second)


@code_roles_only
def test_many_requests_noticing_one_role_change_at_once_audit_it_once(browser, monkeypatch):
    pages = [signed_in(browser, JUNIOR) for _ in range(4)]
    monkeypatch.setitem(identity.DIRECTORY, JUNIOR, dataclasses.replace(identity.DIRECTORY[JUNIOR], role="nurse"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda p: p.get("/api/auth/me").status_code, pages * 2))
    assert set(codes) == {401}
    [entry] = audit("sessions_revoked_role_change")
    assert entry.meta["sessions"] == 4


def test_a_session_from_before_the_migration_keeps_the_role_in_force_at_its_next_request(browser):
    page = signed_in(browser, SENIOR)
    with SessionLocal() as db:
        db.execute(update(UserSession).where(UserSession.id_hash == auth._id_hash(sid(page))).values(role=None, auth_method=None))
        db.commit()
    assert works(page)
    assert row_of(page).role == "senior_doctor"
    assert works(page) and audit("sessions_revoked_role_change") == []


@code_roles_only
def test_the_operator_command_refuses_outside_clinical_mode(client):
    with SessionLocal() as db, pytest.raises(UserFacingError, match="list in code"):
        auth.change_role(db, JUNIOR, "nurse")


def test_the_operator_command_needs_a_user_and_a_role():
    from app import set_role

    assert set_role.main([]) == 2 and set_role.main(["u_kiran"]) == 2


def _set_role_elsewhere(user_id: str, role: str) -> subprocess.CompletedProcess:
    """Run the operator command in a separate process: another worker, with its own copy of the directory."""
    return subprocess.run([sys.executable, "-m", "app.set_role", user_id, role], cwd=BACKEND, capture_output=True,
                          text=True, timeout=180)


@pytest.fixture()
def restore_junior():
    yield
    with SessionLocal() as db:
        db.execute(update(StaffUser).where(StaffUser.id == JUNIOR).values(role="junior_doctor"))
        db.commit()
    identity.load_database_users()


@clinical_only
def test_set_role_changes_the_role_ends_every_session_and_audits_in_one_step(browser, restore_junior):
    first, second = signed_in(browser, JUNIOR), signed_in(browser, JUNIOR)
    done = _set_role_elsewhere(JUNIOR, "nurse")
    assert done.returncode == 0, done.stderr[-2000:]
    assert "junior_doctor -> nurse; 2 session(s) ended" in done.stdout
    assert identity.DIRECTORY[JUNIOR].role == "junior_doctor"  # this worker has not reloaded yet
    assert not works(first) and not works(second)
    assert {row_of(p).revoked_reason for p in (first, second)} == {"role_change"}
    [entry] = audit("role_changed")
    assert (entry.before, entry.after, entry.meta["sessions_revoked"]) == ({"role": "junior_doctor"}, {"role": "nurse"}, 2)
    assert entry.actor_type == "system" and entry.actor_name == "Operator command line"
    fresh = signed_in(browser, JUNIOR)  # this worker's copy is refreshed at sign-in: the new role, not the old
    assert fresh.get("/api/auth/me").json()["user"]["role"] == "nurse" and row_of(fresh).role == "nurse"
    assert identity.DIRECTORY[JUNIOR].role == "nurse"
    no_secret_in_audit(first, second)


@clinical_only
def test_set_role_refuses_bad_input_and_changes_nothing(client, restore_junior):
    for user_id, role, why in ((JUNIOR, "admin", "Unknown role"), (JUNIOR, "integration", "Unknown role"),
                               ("u_nobody", "nurse", "No active staff member"), (JUNIOR, "junior_doctor", "already has")):
        with SessionLocal() as db, pytest.raises(UserFacingError, match=why):
            auth.change_role(db, user_id, role)
    with SessionLocal() as db:
        assert db.get(StaffUser, JUNIOR).role == "junior_doctor"
    assert audit("role_changed") == []


@clinical_only
def test_a_role_changed_directly_in_sql_still_ends_sessions_at_the_next_request(browser, restore_junior, events):
    page = signed_in(browser, JUNIOR)
    with SessionLocal() as db:  # what an operator typing SQL would do; no session is touched here
        db.execute(update(StaffUser).where(StaffUser.id == JUNIOR).values(role="nurse"))
        db.commit()
    assert identity.DIRECTORY[JUNIOR].role == "junior_doctor"  # stale in this worker
    assert not works(page)
    assert row_of(page).revoked_reason == "role_change"
    [entry] = audit("sessions_revoked_role_change")
    assert (entry.meta["role_granted"], entry.meta["role_now"]) == ("junior_doctor", "nurse")
    assert any(e["event"] == "sessions_revoked_role_change" for e in events())
    assert signed_in(browser, JUNIOR).get("/api/auth/me").json()["user"]["role"] == "nurse"


@clinical_only
def test_two_role_changes_at_once_apply_one_after_the_other(browser, restore_junior):
    def change(role):
        with SessionLocal() as db:
            return auth.change_role(db, JUNIOR, role)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, ("nurse", "senior_doctor")))
    entries = sorted(audit("role_changed"), key=lambda e: e.created_at)
    chain = [(e.before["role"], e.after["role"]) for e in entries]
    assert len(chain) == 2 and chain[0][0] == "junior_doctor" and chain[0][1] == chain[1][0]  # the second saw the first
    with SessionLocal() as db:
        assert db.get(StaffUser, JUNIOR).role == chain[1][1]
    assert sorted(before for before, _ in results) == sorted(before for before, _ in chain)


# ---------- A: "Your sessions" ----------

def _list(page) -> list[dict]:
    response = page.get("/api/auth/sessions")
    assert response.status_code == 200, response.text
    return response.json()["sessions"]


def test_people_see_only_their_own_open_sessions_and_which_is_this_browser(browser):
    mine, also_mine = signed_in(browser, SENIOR), signed_in(browser, SENIOR)
    theirs = signed_in(browser, JUNIOR)
    sessions = _list(mine)
    assert len(sessions) == 2 and sessions[0]["current"] is True and sessions[1]["current"] is False
    assert all(set(s) == {"handle", "signed_in_at", "last_active_at", "ends_by", "method", "current"} for s in sessions)
    assert {s["method"] for s in sessions} == {"password"}
    text = json.dumps(sessions)
    for page in (mine, also_mine, theirs):  # no session id or stored hash, for anyone
        assert sid(page) not in text and auth._id_hash(sid(page)).hex() not in text
    assert auth._handle(auth._id_hash(sid(theirs))) not in text
    assert len(_list(theirs)) == 1


def test_ended_expired_and_idle_sessions_are_not_listed(browser):
    page = signed_in(browser, SENIOR)
    signed_out, expired, idle = (signed_in(browser, SENIOR) for _ in range(3))
    signed_out.post("/api/auth/logout", headers=CSRF)
    now = auth._now()
    with SessionLocal() as db:
        db.execute(update(UserSession).where(UserSession.id_hash == auth._id_hash(sid(expired)))  # signed in 8 h ago
                   .values(created_at=now - timedelta(hours=8), expires_at=now - timedelta(seconds=1)))
        db.execute(update(UserSession).where(UserSession.id_hash == auth._id_hash(sid(idle)))
                   .values(last_seen_at=now - timedelta(seconds=settings.session_idle_seconds + 60)))
        db.commit()
    assert [s["current"] for s in _list(page)] == [True]


def test_the_list_is_for_a_signed_in_session_only(client):
    assert client.get("/api/auth/sessions").status_code == 403  # the test harness's header identity has no session


def test_signing_out_another_session_needs_a_recent_password_and_ends_only_that_one(browser):
    page, other, third = signed_in(browser, SENIOR), signed_in(browser, SENIOR), signed_in(browser, SENIOR)
    handle = auth._handle(auth._id_hash(sid(other)))
    refused = page.post("/api/auth/sessions/end", json={"handle": handle}, headers=CSRF)
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"
    assert works(other)
    reauth(page)
    assert page.post("/api/auth/sessions/end", json={"handle": handle}, headers=CSRF).json() == {"ended": 1}
    assert not works(other) and works(page) and works(third)
    assert row_of(other).revoked_reason == "signed_out_elsewhere"
    [entry] = audit("session_ended_by_user")
    assert entry.entity_id == SENIOR and entry.meta["sessions"] == 1 and entry.meta["which"] == "one"
    assert page.post("/api/auth/sessions/end", json={"handle": handle}, headers=CSRF).status_code == 404  # already ended
    no_secret_in_audit(page, other)


def test_this_browsers_own_session_cannot_be_ended_from_the_list(browser):
    page = signed_in(browser, SENIOR)
    reauth(page)
    own = _list(page)[0]["handle"]
    response = page.post("/api/auth/sessions/end", json={"handle": own}, headers=CSRF)
    assert response.status_code == 400 and "sign out" in response.json()["detail"]
    assert works(page) and row_of(page).revoked_at is None


def test_someone_elses_session_or_a_made_up_handle_is_refused_alike(browser):
    page, theirs = signed_in(browser, SENIOR), signed_in(browser, JUNIOR)
    reauth(page)
    for handle in (auth._handle(auth._id_hash(sid(theirs))), "0" * 32):
        response = page.post("/api/auth/sessions/end", json={"handle": handle}, headers=CSRF)
        assert response.status_code == 404 and response.json()["detail"] == "That session has already ended"
    assert page.post("/api/auth/sessions/end", json={"handle": "x" * 65}, headers=CSRF).status_code == 422  # too long
    assert works(theirs)
    assert audit("session_ended_by_user") == []


def test_signing_out_all_other_sessions_keeps_this_one(browser):
    page = signed_in(browser, SENIOR)
    others = [signed_in(browser, SENIOR) for _ in range(2)]
    theirs = signed_in(browser, JUNIOR)
    assert page.post("/api/auth/sessions/end-others", headers=CSRF).status_code == 403  # needs a recent password
    reauth(page)
    assert page.post("/api/auth/sessions/end-others", headers=CSRF).json() == {"ended": 2}
    assert works(page) and works(theirs) and not any(works(p) for p in others)
    assert [s["current"] for s in _list(page)] == [True]
    assert page.post("/api/auth/sessions/end-others", headers=CSRF).json() == {"ended": 0}  # nothing left: no entry
    [entry] = audit("session_ended_by_user")
    assert entry.meta == {**entry.meta, "sessions": 2, "which": "others"}
    no_secret_in_audit(page, *others)


def test_a_recent_password_in_another_session_does_not_count(browser):
    page, other = signed_in(browser, SENIOR), signed_in(browser, SENIOR)
    reauth(other)
    assert page.post("/api/auth/sessions/end-others", headers=CSRF).status_code == 403
    assert works(other)


def test_the_sign_in_method_is_recorded_for_each_way_in(browser, monkeypatch):
    import os

    from app.services import mfa
    from .test_phase2_mfa_and_accounts import enrol, use_settings

    use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset(),
                 mfa_encryption_key=base64.b64encode(os.urandom(32)).decode(), mfa_encryption_key_id="test1")
    seed, backup = enrol(signed_in(browser, SENIOR))
    monkeypatch.setattr(mfa, "_epoch", lambda: __import__("time").time() + 30)
    by_code, by_backup = browser(), browser()
    for page, code in ((by_code, mfa.totp(seed, mfa.current_step())), (by_backup, backup[0])):
        assert page.post("/api/auth/login", json={"username": SENIOR, "password": PASSWORD}, headers=CSRF).json() == {"mfa": "verify", "passkey": False}
        assert page.post("/api/auth/login/mfa", json={"code": code}, headers=CSRF).status_code == 200
        remember_sid(page)
    assert row_of(by_code).auth_method == "password_totp" and row_of(by_backup).auth_method == "password_backup_code"
    methods = {s["method"] for s in _list(by_code)}
    assert {"password", "password_totp", "password_backup_code"} <= methods
