"""Authorization AZ-02 review, finding 1: Hospital A cannot discover, create or recover Hospital B's accounts.

The staff directory is loaded with an explicit hospital filter (identity.load_database_users), not by row-level
security alone, so this holds even for a login that bypasses it (the superuser of the clinical test mode). Hospital
B's rows are written with the owner (migration) login. The operator command runs configured for this hospital (A);
its init_db is replaced by the directory reload it performs. Skipped without the clinical PostgreSQL schema."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app import issue_reset_code, reset_mfa
from app.config import settings
from app.services import identity

from .helpers import ADMIN, SENIOR
from .test_phase2_mfa_and_accounts import CSRF, _fresh  # noqa: F401

OTHER = "az02_other_hospital"
B_SENIOR, B_ADMIN = "az02_b_senior", "az02_b_admin"
FLAGS = ["--reason", "Lost phone, identity confirmed in person", "--operator", "IT on-call (test)"]
pytestmark = pytest.mark.skipif(not (settings.database_url.startswith("postgresql") and settings.clinical_pg_schema),
                                reason="two hospitals need the clinical PostgreSQL schema (tenants table)")


def _owner():
    return create_engine(settings.migration_database_url or settings.database_url, poolclass=NullPool)


def _count(owner, tenant, sql):
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
        return conn.execute(text(sql), {"t": tenant}).scalar()


@pytest.fixture()
def other_hospital(_client, monkeypatch):
    owner = _owner()
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": OTHER})
        conn.execute(text("INSERT INTO tenants (id, name, environment) VALUES (:t, 'AZ-02 other', 'demo') ON CONFLICT DO NOTHING"),
                     {"t": OTHER})
        for uid, role in ((B_SENIOR, "senior_doctor"), (B_ADMIN, "doctor"), (SENIOR, "senior_doctor")):
            conn.execute(text("INSERT INTO users (tenant_id, id, display_name, role) VALUES (:t, :u, :n, :r)"),
                         {"t": OTHER, "u": uid, "n": f"B {uid}", "r": role})
    for module in (issue_reset_code, reset_mfa):
        monkeypatch.setattr(module, "init_db", identity.load_database_users)  # what init_db does for the directory
    try:
        yield owner
    finally:
        with owner.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": OTHER})
            for table in ("password_reset_codes", "user_sessions", "mfa_factors", "mfa_backup_codes"):
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id = :t"), {"t": OTHER})
            conn.execute(text("DELETE FROM users WHERE tenant_id = :t"), {"t": OTHER})
            conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": OTHER})
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
            for uid in (B_SENIOR, B_ADMIN):  # anything wrongly created in hospital A
                conn.execute(text("DELETE FROM password_reset_codes WHERE tenant_id = :t AND user_id = :u"),
                             {"t": settings.tenant_id, "u": uid})
        identity.load_database_users()
        owner.dispose()


def test_directory_holds_only_this_hospitals_staff(other_hospital):
    identity.load_database_users()
    assert B_SENIOR not in identity.DIRECTORY and B_ADMIN not in identity.DIRECTORY
    assert identity.DIRECTORY[SENIOR].name != f"B {SENIOR}"


@pytest.mark.parametrize("target", [B_SENIOR, B_ADMIN])
def test_operator_of_hospital_a_cannot_recover_hospital_b_accounts(other_hospital, target):
    owner = other_hospital
    assert issue_reset_code.main([target, *FLAGS]) == 1
    assert reset_mfa.main([target, *FLAGS]) == 1
    for tenant in (OTHER, settings.tenant_id):
        assert _count(owner, tenant, f"SELECT count(*) FROM password_reset_codes WHERE tenant_id = :t AND user_id = '{target}'") == 0
        assert _count(owner, tenant, f"SELECT count(*) FROM audit_entries WHERE tenant_id = :t AND entity_id = '{target}'") == 0
    assert _count(owner, settings.tenant_id, f"SELECT count(*) FROM users WHERE tenant_id = :t AND id = '{target}'") == 0


def test_same_user_id_in_both_hospitals_touches_only_hospital_a(other_hospital):
    owner = other_hospital
    sql_codes = f"SELECT count(*) FROM password_reset_codes WHERE tenant_id = :t AND user_id = '{SENIOR}'"
    sql_audit = f"SELECT count(*) FROM audit_entries WHERE tenant_id = :t AND entity_id = '{SENIOR}'"
    before_a = _count(owner, settings.tenant_id, sql_audit)
    assert issue_reset_code.main([SENIOR, *FLAGS]) == 0
    assert reset_mfa.main([SENIOR, *FLAGS]) == 0
    assert _count(owner, settings.tenant_id, sql_codes) == 1
    assert _count(owner, settings.tenant_id, sql_audit) == before_a + 2
    assert _count(owner, OTHER, sql_codes) == 0 and _count(owner, OTHER, sql_audit) == 0


def test_browser_admin_of_hospital_a_gets_404_for_hospital_b(_client, other_hospital):
    identity.load_database_users()
    for path in ("reset-code", "mfa-reset"):
        answer = _client.post(f"/api/accounts/{B_SENIOR}/{path}", headers={"X-User-Id": ADMIN, **CSRF})
        assert answer.status_code == 404, answer.text
