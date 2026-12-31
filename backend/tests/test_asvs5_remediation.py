"""ASVS 5.0 remediation, 30 Dec 2026: production refuses what it must not run with, and a sign-in after a run of failed
attempts is reported to its owner.

* 6.2.4 / 6.2.12: production needs an approved common and breached password list (well formed, sorted, at least 3,000
  entries) in enforce mode; a listed password is refused. The lists here are synthetic test data, never a real list.
* 6.4.1 / 6.4.6: in production the operator command sets only the first Admin's password (bootstrap); everyone else
  gets a reset code and chooses their own.
* 6.4.4: in production an authenticator reset needs the identity-check note.
* 6.3.4: LOCAL_DEMO_LOGIN is refused in production.
* 6.3.5: a successful sign-in after at least 3 failed password attempts in the throttle's current run makes one
  notice for the account's owner, on every sign-in path, and never fails the sign-in.
* Independent review fixes: the operator commands need the list too; the list check refuses repeats and checks the end
  of the file; migration 0024 steps down with such a notice present under an owner login without BYPASSRLS.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app import set_password
from app.config import operator_refusal, password_list_problems, settings, startup_problems
from app.db import SessionLocal, utcnow
from app.models import UserNotice
from app.services import auth, breached_passwords, login_limits, mfa, user_notices
from app.services.breached_passwords import MIN_ENTRIES, list_problem

from .helpers import COMMON_TEST_PASSWORD, PRODUCTION_SECURITY, SENIOR, TEST_PASSWORD_LIST, write_password_list
from .test_phase2_mfa_and_accounts import CSRF, _fresh, _later, browser, code_now, enrol, mfa_on, sign_in, signed_in  # noqa: F401

PROD = dataclasses.replace(settings, medibytes_env="production", **PRODUCTION_SECURITY)


def _screening(monkeypatch, **changes):
    """The list settings where they are read: the lookup (breached_passwords) and the enforce decision (auth)."""
    config = dataclasses.replace(settings, **changes)
    monkeypatch.setattr(breached_passwords, "settings", config)
    monkeypatch.setattr(auth, "settings", config)


# ---------- 6.2.4 / 6.2.12: the production password list ----------

def test_a_complete_list_passes_and_production_with_it_has_no_list_problem():
    assert list_problem(TEST_PASSWORD_LIST) is None
    assert password_list_problems(PROD) == []
    assert password_list_problems(dataclasses.replace(settings, medibytes_env="development")) == []


def test_production_refuses_a_missing_list_or_a_mode_that_only_logs():
    no_file = password_list_problems(dataclasses.replace(PROD, breached_passwords_file=""))
    assert any("BREACHED_PASSWORDS_FILE must name" in p for p in no_file)
    only_logs = password_list_problems(dataclasses.replace(PROD, breached_passwords_mode="log"))
    assert any("must be enforce" in p for p in only_logs)
    assert any("must be enforce" in p for p in startup_problems(dataclasses.replace(PROD, breached_passwords_mode="off"),
                                                                under_pytest=False))


def test_a_short_malformed_unsorted_or_unreadable_list_is_refused(tmp_path):
    short = write_password_list(str(tmp_path / "short.txt"), [f"p{i}" for i in range(MIN_ENTRIES - 1)])
    assert f"has {MIN_ENTRIES - 1} entries" in list_problem(short)
    malformed = tmp_path / "malformed.txt"
    malformed.write_text("password123\n")
    assert "line 1 is not" in list_problem(str(malformed))
    unsorted = tmp_path / "unsorted.txt"
    unsorted.write_text("F" * 40 + "\n" + "0" * 40 + "\n")
    assert "not sorted or repeats an entry (line 2)" in list_problem(str(unsorted))
    assert "readable" in list_problem(str(tmp_path / "missing.txt"))
    assert any("not sorted" in p for p in password_list_problems(dataclasses.replace(PROD, breached_passwords_file=str(unsorted))))
    # names and counts only: never a line of the list in the message
    assert "password123" not in list_problem(str(malformed))


def test_a_list_padded_with_one_repeated_entry_is_refused(tmp_path):
    repeated = write_password_list(str(tmp_path / "repeated.txt"), ["the same synthetic password"] * MIN_ENTRIES)
    assert "repeats an entry (line 2)" in list_problem(repeated)


def _long_list(tmp_path, name: str) -> list[bytes]:
    """Lines of a valid synthetic list long enough that its first and last MIN_ENTRIES lines do not overlap."""
    path = write_password_list(str(tmp_path / name), [f"synthetic long-list password {i}" for i in range(3 * MIN_ENTRIES)])
    return Path(path).read_bytes().splitlines(keepends=True)


def test_a_fault_near_the_end_of_a_long_list_is_refused(tmp_path):
    lines = _long_list(tmp_path, "long.txt")
    assert list_problem(str(tmp_path / "long.txt")) is None
    swapped = lines[:-10] + [lines[-9], lines[-10]] + lines[-8:]  # two neighbours out of order, 10 lines from the end
    (tmp_path / "swapped.txt").write_bytes(b"".join(swapped))
    assert "not sorted or repeats an entry (line 2992 of the last 3000)" in list_problem(str(tmp_path / "swapped.txt"))
    repeated = lines[:-1] + [lines[-2]]  # the last line repeats the one before it
    (tmp_path / "tail_repeat.txt").write_bytes(b"".join(repeated))
    assert "repeats an entry" in list_problem(str(tmp_path / "tail_repeat.txt"))
    malformed = lines[:-1] + [b"not a digest at all\n"]
    (tmp_path / "tail_bad.txt").write_bytes(b"".join(malformed))
    problem = list_problem(str(tmp_path / "tail_bad.txt"))
    assert "is not a SHA-1 digest" in problem and "not a digest at all" not in problem


def test_a_very_long_last_line_cannot_hide_the_end_of_the_list(tmp_path):
    lines = _long_list(tmp_path, "long.txt")
    (tmp_path / "long_tail.txt").write_bytes(b"".join(lines[:-1]) + b"F" * 200_000 + b"\n")  # longer than the window
    assert "ends with a line that is not a SHA-1 digest" in list_problem(str(tmp_path / "long_tail.txt"))
    huge_count = lines[-1].rstrip(b"\n") + b":" + b"9" * 25 + b"\n"  # a count no list has: a line too long
    (tmp_path / "long_count.txt").write_bytes(b"".join(lines[:-1]) + huge_count)
    assert "is not a SHA-1 digest" in list_problem(str(tmp_path / "long_count.txt"))
    (tmp_path / "one_line.txt").write_bytes(b"0" * 5_000_000)  # no newline at all: refused without reading it whole
    assert "is not a SHA-1 digest" in list_problem(str(tmp_path / "one_line.txt"))


def test_production_names_an_unreadable_list_once(tmp_path):
    problems = startup_problems(dataclasses.replace(PROD, breached_passwords_file=str(tmp_path / "gone.txt")),
                                under_pytest=False)
    assert sum("readable file" in p for p in problems) == 1


def test_an_unreadable_list_in_enforce_mode_refuses_the_password_instead_of_skipping_the_check(tmp_path, monkeypatch):
    _screening(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=str(tmp_path / "gone.txt"))
    with pytest.raises(ValueError, match="cannot be checked"):
        auth.check_password_policy("a long and unlisted pass phrase 42")


def test_a_listed_password_is_refused_in_enforce_mode_and_an_unlisted_one_is_accepted(monkeypatch):
    _screening(monkeypatch, breached_passwords_mode="enforce", breached_passwords_file=TEST_PASSWORD_LIST)
    with pytest.raises(ValueError):
        auth.check_password_policy(COMMON_TEST_PASSWORD)
    with pytest.raises(ValueError):
        auth.check_password_policy("synthetic test password 2999")
    auth.check_password_policy("a long and unlisted pass phrase 42")


# ---------- 6.3.4: the demo sign-in is refused in production ----------

def test_production_refuses_the_local_demo_sign_in():
    problems = startup_problems(dataclasses.replace(PROD, local_demo_login=True), under_pytest=False)
    assert any("LOCAL_DEMO_LOGIN must be off in production" in p for p in problems)
    assert not any("LOCAL_DEMO_LOGIN" in p for p in startup_problems(PROD, under_pytest=False))


# ---------- 6.4.1 / 6.4.6: operator set_password is bootstrap-only in production ----------

def test_in_production_the_operator_cannot_choose_a_staff_members_password(client, monkeypatch):
    monkeypatch.setattr(set_password, "settings", dataclasses.replace(settings, medibytes_env="production",
                                                                      set_password_bootstrap_only=False))
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, "a long and unlisted pass phrase 42")  # someone has a password already
        assert set_password.bootstrap_refusal(db, SENIOR) == set_password.BOOTSTRAP_ONLY
        assert set_password.bootstrap_refusal(db, "u_meera") == set_password.BOOTSTRAP_ONLY  # not the first any more
    monkeypatch.setattr(set_password, "settings", dataclasses.replace(settings, medibytes_env="development",
                                                                      set_password_bootstrap_only=False))
    with SessionLocal() as db:  # development keeps the documented switch (off by default)
        assert set_password.bootstrap_refusal(db, SENIOR) is None


def test_the_operator_commands_refuse_production_without_the_password_list(monkeypatch):
    """Independent review: set_password, issue_reset_code and reset_mfa share operator_refusal, which now also needs the
    approved list in enforce mode, so no password can be set unscreened from the command line in production."""
    assert operator_refusal(PROD) is None
    for change in ({"breached_passwords_file": ""}, {"breached_passwords_mode": "log"}):
        refusal = operator_refusal(dataclasses.replace(PROD, **change))
        assert refusal and "BREACHED_PASSWORDS" in refusal and "nothing was changed" in refusal
    no_list = dataclasses.replace(PROD, breached_passwords_file="")
    monkeypatch.setattr(set_password, "settings", no_list)

    def never(*_args):
        raise AssertionError("refused before the database or the password prompt")

    monkeypatch.setattr(set_password, "init_db", never)
    monkeypatch.setattr(set_password.getpass, "getpass", never)
    assert set_password.main([SENIOR]) == 1


# ---------- 6.4.4: identity check required for an authenticator reset in production ----------

def test_in_production_an_authenticator_reset_needs_the_identity_check(monkeypatch):
    monkeypatch.setattr(mfa, "settings", dataclasses.replace(settings, medibytes_env="production",
                                                             mfa_reset_requires_identity_check=False))
    assert mfa.identity_check_problem(None) == mfa.IDENTITY_CHECK_NEEDED
    assert mfa.identity_check_problem("   ") == mfa.IDENTITY_CHECK_NEEDED
    assert mfa.identity_check_problem("short") is not None  # still 10 to 300 characters
    assert mfa.identity_check_problem("In person, hospital ID badge checked") is None
    monkeypatch.setattr(mfa, "settings", dataclasses.replace(settings, medibytes_env="development",
                                                             mfa_reset_requires_identity_check=False))
    assert mfa.identity_check_problem(None) is None


# ---------- 6.3.5: a sign-in after a run of failed attempts ----------

@pytest.fixture(autouse=True)
def _no_notices(client):
    """Notices are not part of the demo reset: each test here starts with none."""
    with SessionLocal() as db:
        db.query(UserNotice).delete()
        db.commit()


@pytest.fixture()
def notices_on(monkeypatch):
    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))


def _kinds(user_id: str) -> dict[str, int]:
    with SessionLocal() as db:
        return {n.kind: n.count for n in db.query(UserNotice).filter_by(user_id=user_id)}


def _fail(page, times: int, user_id: str = SENIOR) -> None:
    for _ in range(times):
        assert sign_in(page, user_id, "a wrong synthetic password").status_code == 401


def _reports(user_id: str = SENIOR) -> list[UserNotice]:
    with SessionLocal() as db:
        return db.query(UserNotice).filter_by(user_id=user_id, kind=user_notices.SIGNED_IN_AFTER_FAILURES).all()


def test_a_sign_in_after_three_failed_attempts_tells_the_owner_once(browser, notices_on):
    _fail(browser(), 3)  # counted synchronously by the sign-in throttle: no background write to wait for
    assert sign_in(browser(), SENIOR).status_code == 200
    [notice] = _reports()
    assert notice.count == 3
    text = user_notices.text(notice)
    assert "signed in after 3 failed attempt(s)" in text and "change your password" in text
    assert notice.actor is None and os.sep not in text  # account and count only
    assert sign_in(browser(), SENIOR).status_code == 200  # the success cleared the run: nothing new to report
    assert [n.count for n in _reports()] == [3]


def test_fewer_failures_or_none_make_no_sign_in_notice(browser, notices_on):
    _fail(browser(), 2)
    assert sign_in(browser(), SENIOR).status_code == 200
    assert _reports() == []


def test_the_sign_in_notice_follows_the_notices_switch(browser):
    _fail(browser(), 3)  # notices off: nothing written at all
    assert sign_in(browser(), SENIOR).status_code == 200
    assert _kinds(SENIOR) == {}


def test_a_remembered_browser_is_told_once_per_run_and_of_later_failures(browser, notices_on):
    home, stranger = browser(), browser()
    assert sign_in(home, SENIOR).status_code == 200  # home now holds the device cookie: its sign-ins are trusted
    assert _reports() == []
    _fail(stranger, 3)
    assert sign_in(home, SENIOR).status_code == 200
    assert [n.count for n in _reports()] == [3]
    assert sign_in(home, SENIOR).status_code == 200  # same run, nothing new: no second notice
    assert [n.count for n in _reports()] == [3]
    _fail(stranger, 1)
    assert sign_in(home, SENIOR).status_code == 200  # one more failure: the open notice's count goes up
    assert [n.count for n in _reports()] == [4]
    with SessionLocal() as db:  # the owner dismisses it; a further failure is a new notice
        db.query(UserNotice).filter_by(kind=user_notices.SIGNED_IN_AFTER_FAILURES).update({"dismissed_at": utcnow()})
        db.commit()
    _fail(stranger, 1)
    assert sign_in(home, SENIOR).status_code == 200
    assert sorted(n.count for n in _reports()) == [4, 5]


def test_a_new_run_after_a_sign_in_from_an_unremembered_browser_is_reported_again(browser, notices_on):
    _fail(browser(), 4)  # below the lock threshold
    assert sign_in(browser(), SENIOR).status_code == 200  # an unremembered browser: the run of 4 ends here
    assert [n.count for n in _reports()] == [4]
    _fail(browser(), 3)  # a new, smaller run within 30 minutes is still news to the owner
    assert sign_in(browser(), SENIOR).status_code == 200
    assert sorted(n.count for n in _reports()) == [3, 4]


def test_a_sign_in_finished_with_an_authenticator_code_is_reported(browser, notices_on, mfa_on, monkeypatch):
    seed, _ = enrol(signed_in(browser, SENIOR))
    _fail(browser(), 3)
    page = browser()
    assert sign_in(page, SENIOR).json()["mfa"] == "verify"
    assert _reports() == []  # no session yet, so nothing reported at the password step
    _later(monkeypatch)
    assert page.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF).status_code == 200
    assert [n.count for n in _reports()] == [3]


def test_a_notice_that_cannot_be_written_or_counted_never_fails_the_sign_in(browser, notices_on, monkeypatch):
    def broken(*_args):
        raise RuntimeError("simulated database failure")

    _fail(browser(), 3)
    monkeypatch.setattr(user_notices, "_record_after_failures", broken)
    page = browser()
    assert sign_in(page, SENIOR).status_code == 200 and page.get("/api/auth/me").status_code == 200
    assert _reports() == []
    monkeypatch.undo()
    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))
    _fail(browser(), 3)
    monkeypatch.setattr(login_limits, "recent_failures", broken)
    assert sign_in(browser(), SENIOR).status_code == 200
    assert _reports() == []


def test_break_glass_and_credit_pack_requests_refuse_unexpected_fields(client):
    """ASVS 8.2.3, final pass: the break-glass declaration and the Admin credit purchase take only their own fields."""
    from .helpers import ADMIN, JUNIOR, user

    smuggled = {"reason": "Cardiac arrest call on Ward 4B", "user_id": ADMIN, "minutes": 600}
    assert client.post("/api/care-team/break-glass/pat_ravi", json=smuggled, headers=user(JUNIOR)).status_code == 422
    before = client.get("/api/credits", headers=user(ADMIN)).json()
    assert client.post("/api/credits/packs", json={"size": 5000, "price": 0}, headers=user(ADMIN)).status_code == 422
    assert client.get("/api/credits", headers=user(ADMIN)).json() == before  # nothing was bought
    assert client.post("/api/credits/packs", json={"size": 5000}, headers=user(ADMIN)).status_code == 200


# ---------- independent review: migration 0024 steps down with a notice of the new kind present ----------

ADMIN_URL = settings.migration_database_url or settings.database_url


@pytest.mark.skipif(not ADMIN_URL.startswith("postgresql"), reason="row-level security exists only on PostgreSQL")
def test_migration_0024_steps_down_and_up_with_such_a_notice_under_an_owner_login_without_bypassrls(tmp_path):
    admin = create_engine(make_url(ADMIN_URL), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if not conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar_one():
            pytest.skip("needs a login that can create a role and a database")
        suffix = secrets.token_hex(5)
        role, name, word = f"mb_mig_owner_{suffix}", f"mb_mig_{suffix}", secrets.token_urlsafe(18)
        conn.execute(text(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD \'{word}\''))
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER "{role}"'))
    owner_url = make_url(ADMIN_URL).set(database=name, username=role, password=word).render_as_string(hide_password=False)
    env = {**os.environ, "DATABASE_URL": owner_url, "MIGRATION_DATABASE_URL": "", "CLINICAL_PG_SCHEMA": "1",
           "UPLOADS_DIR": str(tmp_path)}

    def alembic(*args):
        done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=Path(__file__).resolve().parent.parent,
                              env=env, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, done.stderr[-1500:]

    def state():
        with create_engine(make_url(owner_url), poolclass=NullPool).connect() as conn:
            return (conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
                    conn.execute(text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'user_notices'")).scalar_one(),
                    conn.execute(text("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user")).scalar_one())

    def new_kind_rows() -> int:
        with create_engine(make_url(ADMIN_URL).set(database=name), poolclass=NullPool).connect() as conn:
            return conn.execute(text("SELECT count(*) FROM user_notices WHERE kind = 'signed_in_after_failures'")).scalar_one()  # superuser: every hospital

    try:
        alembic("upgrade", "head")
        assert state() == ("0024_notice_after_failures", True, False)
        with create_engine(make_url(ADMIN_URL).set(database=name), poolclass=NullPool).begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, environment) VALUES ('t_mig', 'Migration test', 'demo')"))
            conn.execute(text("INSERT INTO users (tenant_id, id, display_name, role) VALUES ('t_mig', 'u_mig', 'Test', 'nurse')"))
        with create_engine(make_url(owner_url), poolclass=NullPool).begin() as conn:  # as the app writes it: one hospital
            conn.execute(text("SELECT set_config('app.tenant_id', 't_mig', true)"))
            conn.execute(text("INSERT INTO user_notices (id, tenant_id, user_id, kind, count, created_at, last_at) "
                              "VALUES ('ntc_mig', 't_mig', 'u_mig', 'signed_in_after_failures', 3, now(), now())"))
        assert new_kind_rows() == 1
        alembic("downgrade", "0023_task_assigned_user")
        assert state() == ("0023_task_assigned_user", True, False)  # FORCE restored after the delete
        assert new_kind_rows() == 0
        alembic("upgrade", "head")
        assert state() == ("0024_notice_after_failures", True, False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))


# ---------- 8.2.3: sign-in and account requests refuse fields they do not define ----------

def test_sign_in_and_account_requests_refuse_unexpected_fields(browser):
    from .test_phase2_mfa_and_accounts import CSRF

    page = browser()
    smuggled = page.post("/api/auth/login", json={"username": SENIOR, "password": "x" * 20, "role": "doctor"}, headers=CSRF)
    assert smuggled.status_code == 422
    assert page.post("/api/auth/reset", json={"username": SENIOR, "code": "c", "new_password": "p" * 20,
                                              "user_id": "u_meera"}, headers=CSRF).status_code == 422
    assert sign_in(page, SENIOR).status_code == 200  # the exact fields still work
    assert page.post("/api/auth/password", json={"current_password": "a", "new_password": "b", "tenant_id": "other"},
                     headers=CSRF).status_code == 422
    assert page.post("/api/auth/notices/dismiss", json={"id": "n", "user_id": "u_meera"}, headers=CSRF).status_code == 422
