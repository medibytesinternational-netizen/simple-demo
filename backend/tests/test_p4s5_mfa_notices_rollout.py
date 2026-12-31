"""Authorization Phase 4 Step 5: D-AZ-05 (MFA for all four roles, a 14-day log stage in production, then enforce)
and D-AZ-07 (in-app notices on in production), approved 2026-12-29.

Production refuses to start, and the operator commands refuse to run, with MFA off, a missing role, a bad MFA key, a
missing, unreadable, past or too distant log deadline, or USER_NOTICES off. The first deadline is fixed per hospital in
security_rollout (migration 0020): configuration can shorten it, never extend it, and the application login cannot
change the row (PostgreSQL tests). After the deadline MFA is enforced without a restart. Development and test are
unchanged.

Test-only secrets are generated per run; none is a real credential."""

from __future__ import annotations

import dataclasses
import json
import threading
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app import config as config_module
from app import issue_reset_code, reset_mfa, set_password
from app.config import (effective_mfa_mode, hospital_today, production_security_problems, security_notices, settings,
                        startup_problems)
from app.db import SessionLocal, engine
from app.models import AuditEntry, PasswordResetCode, StaffUser, UserNotice
from app.services import mfa, security_rollout, user_notices
from app.services.identity import ROLE_LABELS

from .helpers import JUNIOR, NURSE, SENIOR, TEST_PASSWORD_LIST
from .test_phase2_mfa_and_accounts import (CSRF, TEST_MFA_KEY, _fresh, browser, events, sign_in,  # noqa: F401
                                           signed_in)

TODAY = hospital_today()
ALL_ROLES = frozenset(ROLE_LABELS)
PROD = dataclasses.replace(settings, medibytes_env="production", mfa_mode="enforce", mfa_required_roles=ALL_ROLES,
                           mfa_encryption_key=TEST_MFA_KEY, mfa_encryption_key_id="test1", user_notices="on",
                           mfa_log_until="", breached_passwords_mode="enforce",  # ASVS 6.2.4: the list is required
                           breached_passwords_file=TEST_PASSWORD_LIST)
PG = settings.database_url.startswith("postgresql")
FLAGS = ["--reason", "Lost phone, identity confirmed in person", "--operator", "IT on-call (test)"]


def prod(**changes):
    return dataclasses.replace(PROD, **changes)


def log_until(days: int, **changes):
    return prod(mfa_mode="log", mfa_log_until=(TODAY + timedelta(days=days)).isoformat(), **changes)


# ---------- configuration (no database) ----------

def test_a_complete_production_configuration_has_no_problems():
    assert production_security_problems(PROD, TODAY) == []
    assert production_security_problems(log_until(0), TODAY) == []  # the deadline day itself is still log
    assert production_security_problems(log_until(14), TODAY) == []  # exactly 14 days ahead


@pytest.mark.parametrize("changes, words", [
    ({"mfa_mode": "off"}, "MFA_MODE='off' is refused in production"),
    ({"mfa_mode": "log"}, "needs MFA_LOG_UNTIL"),
    ({"mfa_mode": "log", "mfa_log_until": "next week"}, "MFA_LOG_UNTIL is not a date"),
    ({"mfa_mode": "log", "mfa_log_until": "2027-13-40"}, "MFA_LOG_UNTIL is not a date"),
    ({"mfa_mode": "log", "mfa_log_until": (TODAY - timedelta(days=1)).isoformat()}, "The MFA log period ended on"),
    ({"mfa_mode": "log", "mfa_log_until": (TODAY + timedelta(days=15)).isoformat()}, "more than 14 days ahead"),
    ({"mfa_required_roles": ALL_ROLES - {"nurse"}}, "leaves out nurse"),
    ({"mfa_required_roles": frozenset({"doctor"})}, "leaves out junior_doctor, nurse, senior_doctor"),
    ({"mfa_mode": "log", "mfa_log_until": TODAY.isoformat(), "mfa_required_roles": ALL_ROLES - {"junior_doctor"}},
     "leaves out junior_doctor"),
    ({"mfa_encryption_key": ""}, "MFA_ENCRYPTION_KEY"),
    ({"mfa_encryption_key": "not-a-key"}, "MFA_ENCRYPTION_KEY"),
    ({"user_notices": "off"}, "USER_NOTICES must be on in production"),
])
def test_production_refuses_each_unsafe_setting(changes, words):
    problems = production_security_problems(prod(**changes), TODAY)
    assert any(words in p for p in problems), problems
    assert any(words in p for p in startup_problems(prod(**changes), under_pytest=True))  # the start-up refuses it
    assert not any(TEST_MFA_KEY in p for p in problems)  # names only, never a key value


@pytest.mark.parametrize("environment", ["development", "test", ""])
def test_development_and_test_are_unchanged(environment):
    relaxed = dataclasses.replace(settings, medibytes_env=environment, mfa_mode="off", user_notices="off",
                                  mfa_required_roles=frozenset(), mfa_log_until="")
    assert production_security_problems(relaxed, TODAY) == []
    assert effective_mfa_mode(dataclasses.replace(relaxed, mfa_mode="log", mfa_log_until="2000-01-01"), TODAY) == "log"
    assert effective_mfa_mode(relaxed, TODAY) == "off"


def test_the_effective_mode_turns_to_enforce_the_day_after_the_deadline():
    config = log_until(3)
    assert effective_mfa_mode(config, TODAY) == "log"
    assert effective_mfa_mode(config, TODAY + timedelta(days=3)) == "log"
    assert effective_mfa_mode(config, TODAY + timedelta(days=4)) == "enforce"
    assert effective_mfa_mode(config, TODAY, deadline=TODAY - timedelta(days=1)) == "enforce"  # the fixed one wins
    assert effective_mfa_mode(prod(mfa_mode="log"), TODAY) == "enforce"  # no deadline: fails closed
    assert effective_mfa_mode(prod(mfa_mode="log", mfa_log_until="soon"), TODAY) == "enforce"
    assert effective_mfa_mode(PROD, TODAY) == "enforce"


def test_production_warns_with_the_deadline_during_the_log_stage():
    notices = security_notices(log_until(5, breached_passwords_mode="enforce", breached_passwords_file="list.txt",
                                         password_context_words=frozenset({"stmarys"}), legacy_backup_codes_accepted=False,
                                         totp_accept_previous_step=False))
    assert notices == [f"MFA_MODE=log until {(TODAY + timedelta(days=5)).isoformat()}: staff without a second step can "
                       "still sign in with a password alone; MFA is enforced from the next day"]


# ---------- the switch to enforce happens while running ----------

@pytest.fixture()
def production_mfa(monkeypatch):
    """MFA decisions as in production, in the log stage until today (other modules keep the test settings)."""
    monkeypatch.setattr(mfa, "settings", log_until(0))
    monkeypatch.setattr(security_rollout, "_deadline", None)
    return monkeypatch


@pytest.mark.parametrize("user_id", [NURSE, JUNIOR, SENIOR])
def test_every_role_is_asked_to_set_up_mfa_once_the_deadline_has_passed(browser, production_mfa, user_id):
    assert mfa.mode() == "log"
    assert "user" in sign_in(browser(), user_id).json()  # log stage: still signs in with the password
    production_mfa.setattr(mfa, "hospital_today", lambda: TODAY + timedelta(days=1))  # same process, next day
    assert mfa.mode() == "enforce"
    answer = sign_in(browser(), user_id).json()
    assert answer["mfa"] == "setup" and "user" not in answer  # no session before a second step is set up


def test_the_fixed_deadline_is_used_at_runtime(production_mfa):
    production_mfa.setattr(mfa, "settings", log_until(10))
    production_mfa.setattr(security_rollout, "_deadline", TODAY - timedelta(days=1))  # the database's is earlier
    assert mfa.mode() == "enforce"


# ---------- operator commands ----------

UNSAFE = [{"mfa_mode": "off"}, {"user_notices": "off"}, {"mfa_required_roles": frozenset({"doctor"})},
          {"mfa_mode": "log", "mfa_log_until": ""}, {"mfa_encryption_key": ""}]


@pytest.mark.parametrize("changes", UNSAFE)
def test_operator_commands_refuse_unsafe_production_settings_and_change_nothing(monkeypatch, capsys, changes):
    unsafe = prod(**changes)
    for module in (issue_reset_code, reset_mfa, set_password):
        monkeypatch.setattr(module, "settings", unsafe)
        monkeypatch.setattr(module, "init_db", lambda: pytest.fail("refused before the database is opened"))
    monkeypatch.setattr(set_password.getpass, "getpass", lambda *_: pytest.fail("refused before asking"))
    with SessionLocal() as db:
        before = (db.query(PasswordResetCode).count(), db.query(AuditEntry).count(), db.query(UserNotice).count(),
                  db.get(StaffUser, NURSE).password_hash if db.get(StaffUser, NURSE) else None)
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 1
    assert reset_mfa.main([SENIOR, *FLAGS]) == 1
    assert set_password.main([NURSE]) == 1
    assert capsys.readouterr().err.count("Refusing in production") == 3
    with SessionLocal() as db:
        after = (db.query(PasswordResetCode).count(), db.query(AuditEntry).count(), db.query(UserNotice).count(),
                 db.get(StaffUser, NURSE).password_hash if db.get(StaffUser, NURSE) else None)
    assert after == before


def test_operator_commands_run_with_safe_production_settings(monkeypatch, capsys):
    for module in (issue_reset_code, reset_mfa):
        monkeypatch.setattr(module, "settings", PROD)
        monkeypatch.setattr(module, "init_db", lambda: None)
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0  # AZ-02 operator recovery still works
    assert reset_mfa.main([SENIOR, *FLAGS]) == 0
    assert issue_reset_code.main([SENIOR]) == 1  # and still needs its reason and operator name
    for module in (issue_reset_code, reset_mfa):  # without the approved password list they refuse (independent review)
        monkeypatch.setattr(module, "settings", prod(breached_passwords_file=""))
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 1
    assert reset_mfa.main([SENIOR, *FLAGS]) == 1


# ---------- notices ----------

@pytest.fixture()
def notices_on(monkeypatch):
    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))


def test_an_operator_reset_code_tells_its_owner_without_the_code(monkeypatch, capsys, notices_on, events, caplog):
    monkeypatch.setattr(issue_reset_code, "init_db", lambda: None)
    assert issue_reset_code.main([NURSE]) == 0
    code = capsys.readouterr().out.strip().splitlines()[-1]
    with SessionLocal() as db:
        rows = db.query(UserNotice).filter(UserNotice.kind == "password_reset_code_issued").all()
        assert [(r.user_id, r.actor) for r in rows] == [(NURSE, "operator")]
        shown = user_notices.open_for(db, NURSE)
        assert user_notices.open_for(db, JUNIOR) == []  # nobody else sees it
        assert not user_notices.dismiss(db, JUNIOR, rows[0].id)  # nor dismisses it
    assert shown[0]["text"].startswith("A password reset code was issued for your account by the server operator")
    stored = json.dumps([{c.name: str(getattr(r, c.name)) for c in r.__table__.columns} for r in rows])
    for place in (stored, json.dumps(shown), json.dumps(events()), caplog.text):
        assert code not in place and code.replace("-", "") not in place


def test_a_credential_change_fails_closed_when_its_notice_cannot_be_written(monkeypatch, notices_on):
    monkeypatch.setattr(issue_reset_code, "init_db", lambda: None)

    def broken(*_args, **_kwargs):
        raise RuntimeError("notice store unavailable (test)")

    monkeypatch.setattr(user_notices, "on_audit", broken)
    with pytest.raises(RuntimeError, match="notice store unavailable"):
        issue_reset_code.main([NURSE])
    with SessionLocal() as db:  # the code, its audit entry and the notice went together: none of them exists
        assert db.query(PasswordResetCode).filter(PasswordResetCode.user_id == NURSE).count() == 0
        assert db.query(AuditEntry).filter(AuditEntry.action == "password_reset_code_issued",
                                           AuditEntry.entity_id == NURSE).count() == 0


# ---------- the fixed deadline in the database (PostgreSQL) ----------

pg_only = pytest.mark.skipif(not (PG and settings.clinical_pg_schema),
                             reason="security_rollout exists in the clinical PostgreSQL schema (migration 0020) only")
OTHER = "p4s5_other_hospital"


def _owner():
    return create_engine(settings.migration_database_url or settings.database_url, poolclass=NullPool)


def _as(conn, tenant):
    conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


def _wipe(owner, tenant):
    """Test clean-up only: the owner switches the trigger off, as an authorised migration would."""
    with owner.begin() as conn:
        _as(conn, tenant)
        conn.execute(text("ALTER TABLE security_rollout DISABLE TRIGGER trg_security_rollout_fixed"))
        conn.execute(text("DELETE FROM security_rollout WHERE tenant_id = :t"), {"t": tenant})
        conn.execute(text("ALTER TABLE security_rollout ENABLE TRIGGER trg_security_rollout_fixed"))


@pytest.fixture()
def rollout(_client, monkeypatch):
    owner = _owner()
    _wipe(owner, settings.tenant_id)
    monkeypatch.setattr(security_rollout, "_deadline", None)
    yield owner
    _wipe(owner, settings.tenant_id)
    owner.dispose()


def _establish(config, today=TODAY):
    with engine.begin() as conn:  # the application login, as init_db uses it
        _as(conn, settings.tenant_id)
        return security_rollout.establish(conn, config, today)


def _stored(owner, tenant=None):
    with owner.begin() as conn:
        _as(conn, tenant or settings.tenant_id)
        return conn.execute(text("SELECT mfa_log_until FROM security_rollout WHERE tenant_id = :t"),
                            {"t": tenant or settings.tenant_id}).scalar()


def _superuser() -> bool:
    with engine.connect() as conn:
        return bool(conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar())


@pg_only
def test_the_first_production_start_fixes_the_deadline_and_configuration_cannot_extend_it(rollout):
    first = TODAY + timedelta(days=10)
    assert _establish(log_until(10)) == first
    assert _stored(rollout) == first
    with pytest.raises(RuntimeError, match="cannot be extended by configuration"):
        _establish(log_until(14))
    assert _stored(rollout) == first  # unchanged
    assert _establish(log_until(5)) == TODAY + timedelta(days=5)  # configuration may shorten it for this process
    assert _stored(rollout) == first  # but the stored one stays
    assert security_rollout.deadline() == TODAY + timedelta(days=5)


@pg_only
def test_a_passed_fixed_deadline_refuses_log_and_enforce_closes_the_log_stage(rollout):
    assert _establish(log_until(2)) == TODAY + timedelta(days=2)
    with pytest.raises(RuntimeError, match="log period ended"):
        _establish(log_until(2), today=TODAY + timedelta(days=3))
    assert _establish(PROD, today=TODAY + timedelta(days=3)) == TODAY + timedelta(days=2)  # enforce starts


@pg_only
def test_a_first_start_in_enforce_mode_rules_out_a_later_log_stage(rollout):
    assert _establish(PROD) == TODAY - timedelta(days=1)
    with pytest.raises(RuntimeError, match="cannot be extended"):
        _establish(log_until(14))


@pg_only
def test_the_application_login_cannot_change_or_remove_the_deadline(rollout):
    _establish(log_until(7))
    for statement in ("UPDATE security_rollout SET mfa_log_until = mfa_log_until + 30 WHERE tenant_id = :t",
                      "DELETE FROM security_rollout WHERE tenant_id = :t", "TRUNCATE security_rollout"):
        with pytest.raises(Exception), engine.begin() as conn:  # refused by grant (restricted) or trigger (any login)
            _as(conn, settings.tenant_id)
            conn.execute(text(statement), {"t": settings.tenant_id})
    assert _stored(rollout) == TODAY + timedelta(days=7)
    with pytest.raises(Exception), rollout.begin() as conn:  # the trigger stops even the owner without a migration
        _as(conn, settings.tenant_id)
        conn.execute(text("UPDATE security_rollout SET mfa_log_until = mfa_log_until + 30 WHERE tenant_id = :t"),
                     {"t": settings.tenant_id})
    assert _stored(rollout) == TODAY + timedelta(days=7)


@pg_only
def test_the_database_login_checks_cover_the_fixed_table(rollout):
    from app.db_roles import rollout_problems

    with engine.connect() as conn:
        problems = rollout_problems(conn)
    if _superuser():  # the clinical test mode's superuser could change it: reported (production refuses it)
        assert any("can UPDATE security_rollout" in p for p in problems)
    else:  # the restricted application login
        assert problems == []


@pg_only
def test_concurrent_first_starts_fix_one_deadline(rollout):
    wanted = [TODAY + timedelta(days=d) for d in (3, 6, 9, 12)]
    results: dict = {}

    def start(until):
        try:
            results[until] = _establish(prod(mfa_mode="log", mfa_log_until=until.isoformat()))
        except RuntimeError as exc:
            results[until] = exc

    threads = [threading.Thread(target=start, args=(until,)) for until in wanted]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stored = _stored(rollout)
    assert stored in wanted
    with rollout.begin() as conn:
        _as(conn, settings.tenant_id)
        assert conn.execute(text("SELECT count(*) FROM security_rollout WHERE tenant_id = :t"),
                            {"t": settings.tenant_id}).scalar() == 1
    for until, result in results.items():  # later wishes were refused; none replaced the first
        assert isinstance(result, RuntimeError) if until > stored else result == until


@pytest.fixture()
def other_hospital(rollout):
    owner = rollout
    with owner.begin() as conn:
        _as(conn, OTHER)
        conn.execute(text("INSERT INTO tenants (id, name, environment) VALUES (:t, 'P4S5 other', 'demo') ON CONFLICT DO NOTHING"),
                     {"t": OTHER})
        conn.execute(text("INSERT INTO users (tenant_id, id, display_name, role) VALUES (:t, :u, 'B senior', 'senior_doctor')"),
                     {"t": OTHER, "u": SENIOR})
        conn.execute(text("INSERT INTO security_rollout (tenant_id, mfa_log_until) VALUES (:t, :d)"),
                     {"t": OTHER, "d": TODAY + timedelta(days=1)})
        conn.execute(text("INSERT INTO user_notices (tenant_id, id, user_id, kind, actor, count, created_at, last_at) "
                          "VALUES (:t, 'ntc_p4s5_other', :u, 'password_reset', 'admin', 1, now(), now())"),
                     {"t": OTHER, "u": SENIOR})
    try:
        yield owner
    finally:
        _wipe(owner, OTHER)
        with owner.begin() as conn:
            _as(conn, OTHER)
            conn.execute(text("DELETE FROM user_notices WHERE tenant_id = :t"), {"t": OTHER})
            conn.execute(text("DELETE FROM users WHERE tenant_id = :t"), {"t": OTHER})
            conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": OTHER})


@pg_only
def test_each_hospital_has_its_own_deadline_and_notices(other_hospital, notices_on):
    owner = other_hospital
    assert _establish(log_until(9)) == TODAY + timedelta(days=9)  # B's earlier deadline is not this hospital's
    assert _stored(owner, OTHER) == TODAY + timedelta(days=1)
    with SessionLocal() as db:  # the same user id in both hospitals: B's notice is not shown or dismissed here
        assert all(n["id"] != "ntc_p4s5_other" for n in user_notices.open_for(db, SENIOR))
        assert not user_notices.dismiss(db, SENIOR, "ntc_p4s5_other")
    if not _superuser():  # row-level security: the application login sees only its own hospital's row
        with engine.begin() as conn:
            _as(conn, settings.tenant_id)
            assert conn.execute(text("SELECT tenant_id FROM security_rollout")).scalars().all() == [settings.tenant_id]


def test_config_module_exposes_the_14_day_limit():
    assert config_module.MFA_LOG_MAX_DAYS == 14
