"""Authorization AZ-17: the per-worker staff directory follows the users table without a restart and is never
seen empty during a reload.

The reload itself runs only in clinical mode (the users table is the source there); the in-place replacement
is checked everywhere.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import StaffUser
from app.services import auth, identity, login_limits, password_pepper

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR

PASSWORD = "test-only-password-1"  # test-only; never a real password
CSRF = {"X-Requested-With": "MediBytes"}
clinical_only = pytest.mark.skipif(not settings.clinical_pg_schema, reason="the directory follows the users table only in clinical mode")


def _sign_in(page: TestClient, user_id: str):
    return page.post("/api/auth/login", json={"username": user_id, "password": PASSWORD}, headers=CSRF)


def _set_active(user_id: str, active: bool) -> None:
    with SessionLocal() as db:
        db.get(StaffUser, user_id).is_active = active
        db.commit()


@pytest.fixture()
def newcomer(client):
    """A nurse added to the users table after start-up (as an operator would), with a test password."""
    login_limits.reset()
    user_id = f"u_az17_{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(StaffUser(tenant_id=settings.tenant_id, id=user_id, display_name="Nurse Zed Added", role="nurse",
                         is_person=True, is_active=True,
                         password_hash=password_pepper.seal(user_id, auth.hash_password(PASSWORD, user_id))))
        db.commit()
    try:
        yield user_id
    finally:
        _set_active(user_id, False)  # inert; about fifteen tables refer to users, so it is not deleted
        identity.load_database_users()
        login_limits.reset()


# ---------------------------------------------------------------- in-place replacement (every mode)
def test_a_replacement_never_leaves_a_shared_dict_empty_or_missing_a_kept_entry():
    shared = {f"keep_{i}": i for i in range(200)} | {"old": -1}
    wanted = {f"keep_{i}": i + 1 for i in range(200)} | {"new": -2}
    misses, stop = [], threading.Event()

    def look():
        while not stop.is_set():
            if not shared or "keep_150" not in shared:
                misses.append(1)

    reader = threading.Thread(target=look)
    reader.start()
    try:
        for _ in range(300):
            identity._replace_in_place(shared, wanted)
            identity._replace_in_place(shared, {**wanted, "old": -1})
    finally:
        stop.set()
        reader.join()
    assert misses == []
    identity._replace_in_place(shared, wanted)
    assert shared == wanted  # stale keys removed, new and changed ones in


def test_the_shared_directory_objects_are_kept_across_a_reload(_client):  # _client: the schema exists
    before = (id(identity.DIRECTORY), id(identity.USERS), id(identity.TASK_ASSIGNEES))
    identity.load_database_users()
    assert (id(identity.DIRECTORY), id(identity.USERS), id(identity.TASK_ASSIGNEES)) == before


# ---------------------------------------------------------------- following the users table (clinical mode)
@clinical_only
def test_staff_added_after_start_up_can_sign_in_without_a_restart(newcomer):
    assert newcomer not in identity.DIRECTORY
    page = TestClient(app)
    assert _sign_in(page, newcomer).status_code == 200
    assert page.get("/api/auth/me").json()["user"]["id"] == newcomer
    assert identity.DIRECTORY[newcomer].role == "nurse"
    assert newcomer in [u.id for u in identity.USERS]


@clinical_only
def test_deactivated_staff_leave_the_directory_and_task_routing_and_return_when_reactivated(newcomer):
    page = TestClient(app)
    assert _sign_in(page, newcomer).status_code == 200
    assert identity.TASK_ASSIGNEES["nurse"].id == newcomer  # by name, the last nurse in the fixed order

    _set_active(newcomer, False)
    assert page.get("/api/auth/me").status_code == 401  # their session ends at the next request
    assert newcomer not in identity.DIRECTORY
    assert newcomer not in [u.id for u in identity.USERS]
    assert identity.TASK_ASSIGNEES["nurse"].id == NURSE  # routing falls back to the remaining nurse

    _set_active(newcomer, True)
    again = TestClient(app)
    assert _sign_in(again, newcomer).status_code == 200
    assert newcomer in identity.DIRECTORY and identity.TASK_ASSIGNEES["nurse"].id == newcomer


@clinical_only
def test_requests_during_reloads_never_get_a_spurious_401(client):
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, PASSWORD)
    page = TestClient(app)
    assert _sign_in(page, SENIOR).status_code == 200
    stop = threading.Event()

    def reload_repeatedly():
        while not stop.is_set():
            identity.load_database_users()

    reloader = threading.Thread(target=reload_repeatedly)
    reloader.start()
    try:
        statuses = [page.get("/api/auth/me").status_code for _ in range(40)]
    finally:
        stop.set()
        reloader.join()
    assert statuses == [200] * 40
    assert {ADMIN, SENIOR, JUNIOR, NURSE} <= set(identity.DIRECTORY)
