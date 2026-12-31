"""Phase 4: row-level security is proved with the real application login, never with a superuser.

Row-level security (alembic 0006) isolates hospitals only if the login the app runs as cannot get around
it. These tests create that login (app/db_roles.py: not a superuser, no BYPASSRLS, owns nothing), connect
as it, and check what it can and cannot see and change in two hospitals' rows. The superuser/owner login
is used only to set up and remove test rows and to read the catalog, never for an isolation assertion.

They run on the clinical PostgreSQL schema (TEST_CLINICAL_SCHEMA=1); SQLite has no row-level security and
no tenants, so there they are skipped. The configuration checks at the top run everywhere.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import db as db_module
from app.config import Settings, settings, startup_problems
from app.db import TenantSession
from app.db_roles import delete_problems, login_can_delete, provision_app_role, rls_problems, role_problems
from app.models import Alert, Encounter, Patient, Task
from app.seed import ensure_seed
from app.services import auth

from .helpers import ADMIN, PRODUCTION_SECURITY, user

A, B = "rls_hospital_a", "rls_hospital_b"
WHEN = datetime(2026, 10, 20, 9, 0)
LIVE = settings.database_url.startswith("postgresql") and settings.clinical_pg_schema
needs_pg = pytest.mark.skipif(not LIVE, reason="row-level security exists only in the clinical PostgreSQL schema")


# ---------------------------------------------------------------- configuration (every database)
def _production(**changes) -> Settings:
    fields = dict(
        medibytes_env="production", session_secret="s" * 40, system_link_secret="t" * 40,
        database_url="postgresql+psycopg://medibytes_app:x@db/medibytes", clinical_pg_schema=True,
        migration_database_url="postgresql+psycopg://medibytes_migrator:y@db/medibytes", **PRODUCTION_SECURITY,
    )
    return dataclasses.replace(settings, **{**fields, **changes})


def test_production_on_postgresql_needs_a_separate_owner_login_for_migrations():
    assert startup_problems(_production(), under_pytest=False) == []
    missing = startup_problems(_production(migration_database_url=""), under_pytest=False)
    assert len(missing) == 1 and "MIGRATION_DATABASE_URL must be set" in missing[0]
    same = _production(migration_database_url="postgresql+psycopg://medibytes_app:x@db/medibytes")
    assert any("must be different logins" in p for p in startup_problems(same, under_pytest=False))
    # Names only: no URL, user or password reaches the messages.
    assert not any("medibytes_app" in p or ":x@" in p for p in missing + startup_problems(same, under_pytest=False))


def test_sqlite_and_development_need_no_migration_login():
    sqlite = dataclasses.replace(_production(), database_url="sqlite:///x.db", clinical_pg_schema=False,
                                 migration_database_url="", demo_sqlite_ok=True)  # production on SQLite needs the demo opt-in (AUD-05)
    assert startup_problems(sqlite, under_pytest=False) == []
    development = dataclasses.replace(_production(migration_database_url=""), medibytes_env="development")
    assert startup_problems(development, under_pytest=False) == []


def test_provisioning_refuses_a_bad_role_name_or_an_empty_password():
    for name in ("Medibytes", "x", "app;drop table tasks", "1app", "a" * 60):
        with pytest.raises(ValueError):
            provision_app_role(None, name, "pw")
    with pytest.raises(ValueError):
        provision_app_role(None, "medibytes_app", "")


# ---------------------------------------------------------------- the fixture: two hospitals, one real login
def _count(conn, table: str, tenant: str | None = None) -> int:
    where, params = ("WHERE tenant_id = :t", {"t": tenant}) if tenant else ("", {})
    return conn.execute(text(f'SELECT count(*) FROM "{table}" {where}'), params).scalar_one()


@contextmanager
def as_tenant(engine, tenant: str | None, *, commit: bool = False):
    """One transaction as the given hospital (None: no tenant named at all), rolled back unless commit."""
    with engine.connect() as conn:
        tx = conn.begin()
        if tenant is not None:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
        try:
            yield conn
        except BaseException:
            if tx.is_active:  # a Session on this connection may already have rolled it back
                tx.rollback()
            raise
        else:
            tx.commit() if commit else tx.rollback()


def _refused(engine, tenant, sql, params: dict | None = None, *, rls: bool | None = None) -> None:
    """The statement (or the statements, run in turn in one transaction) must fail. With rls=True it must be
    the row-level-security policy that refuses it, not a missing column or privilege."""
    with pytest.raises(DBAPIError) as caught:
        with as_tenant(engine, tenant) as conn:
            for statement in (sql,) if isinstance(sql, str) else sql:
                conn.execute(text(statement), params or {})
    message = str(caught.value.orig)
    if rls is not None:
        assert ("row-level security" in message) is rls, message


@pytest.fixture(scope="module")
def rls(_client):  # _client: the app has started, so the database is migrated
    if not LIVE:
        pytest.skip("row-level security exists only in the clinical PostgreSQL schema")
    admin_url = settings.migration_database_url or settings.database_url
    admin = create_engine(admin_url, poolclass=NullPool)
    with admin.connect() as conn:
        can_create = conn.execute(text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")).scalar_one()
        if not can_create:
            pytest.skip("needs an owner login that can create roles (set TEST_MIGRATION_DATABASE_URL)")
        tables = [r[0] for r in conn.execute(text("""
            SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND EXISTS (
              SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
            ORDER BY 1"""))]
        views = [r[0] for r in conn.execute(text("""
            SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'v' ORDER BY 1"""))]
    suffix = secrets.token_hex(4)
    roles = {name: f"mb_rls_{name}_{suffix}" for name in ("demo", "prod", "wide")}
    password = secrets.token_urlsafe(24)

    def login(role):
        return create_engine(make_url(admin_url).set(username=role, password=password), poolclass=NullPool)

    try:
        with admin.begin() as conn:
            provision_app_role(conn, roles["demo"], password, allow_delete=True)
            provision_app_role(conn, roles["prod"], password, allow_delete=False)
            provision_app_role(conn, roles["wide"], password, allow_delete=False)
            # `wide` is also given write rights on tenants, to prove the policy (not just a missing privilege) protects it.
            conn.execute(text(f'GRANT INSERT, UPDATE, DELETE ON tenants TO "{roles["wide"]}"'))
        with Session(admin) as db:  # superuser: sets the rows up, never asserts isolation
            for tenant in (A, B):
                db.execute(text("INSERT INTO tenants (id, name, timezone, environment) VALUES (:t, :n, 'Asia/Kolkata', 'demo')"), {"t": tenant, "n": f"Hospital {tenant}"})
            for tenant, mrn in ((A, "MB-9101"), (B, "MB-9102")):
                db.add(Patient(id="pat_rls", mrn=mrn, name=f"Patient of {tenant}", age=40, sex="Male", allergies=[], problems=[], tenant_id=tenant))
            db.flush()
            for tenant in (A, B):
                db.add(Encounter(id="enc_rls", patient_id="pat_rls", kind="OPD", status="active", admitted_at=WHEN, tenant_id=tenant))
            db.flush()
            for tenant in (A, B):  # the same ids in both hospitals: only the tenant tells them apart
                db.add(Task(id="tsk_rls", patient_id="pat_rls", encounter_id="enc_rls", title=f"Task of {tenant}", status="accepted", tenant_id=tenant))
                db.add(Alert(id="alr_rls", patient_id="pat_rls", encounter_id="enc_rls", rule_id="R1", dedupe_key="R1:rls", status="open",
                             title=f"Alert of {tenant}", evidence_event_ids=[], tenant_id=tenant))
            db.add(Task(id="tsk_only_a", patient_id="pat_rls", encounter_id="enc_rls", title="Only A", status="accepted", tenant_id=A))
            db.add(Task(id="tsk_only_b", patient_id="pat_rls", encounter_id="enc_rls", title="Only B", status="accepted", tenant_id=B))
            db.commit()
        yield SimpleNamespace(admin=admin, app=login(roles["demo"]), prod=login(roles["prod"]), wide=login(roles["wide"]), login=login,
                              tables=tables, views=views, roles=roles, password=password)
    finally:
        with admin.begin() as conn:
            for table in ("alerts", "tasks", "encounters", "patients"):
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id IN (:a, :b)"), {"a": A, "b": B})
            conn.execute(text("DELETE FROM tenants WHERE id IN (:a, :b)"), {"a": A, "b": B})
            for role in roles.values():
                if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first():
                    conn.execute(text(f'DROP OWNED BY "{role}"'))
                    conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


# ---------------------------------------------------------------- the login cannot get around the policy
@needs_pg
def test_the_application_login_is_a_plain_login_that_owns_nothing(rls):
    for engine in (rls.app, rls.prod):
        with as_tenant(engine, A) as conn:
            who, superuser, bypass = conn.execute(text(
                "SELECT current_user, r.rolsuper, r.rolbypassrls FROM pg_roles r WHERE r.rolname = current_user")).one()
            assert who in rls.roles.values() and superuser is False and bypass is False
            assert role_problems(conn) == []


@needs_pg
def test_the_application_login_cannot_switch_row_security_off_or_change_the_schema(rls):
    forbidden = [
        ("SET row_security = off", "SELECT count(*) FROM tasks"),  # errors instead of ignoring the policy
        "ALTER TABLE tasks DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE tasks NO FORCE ROW LEVEL SECURITY",
        "DROP POLICY tenant_isolation ON tasks",
        "CREATE POLICY open_to_all ON tasks USING (true)",
        "CREATE TABLE sneaky (id int)",
        "TRUNCATE tasks",
        "SET ROLE postgres",
        "SET session_replication_role = replica",                   # would switch off triggers
        "SELECT count(*) FROM alembic_version",
        "UPDATE tenants SET environment = 'production'",
        "INSERT INTO tenants (id, name, timezone, environment) VALUES ('x', 'x', 'Asia/Kolkata', 'demo')",
    ]
    for sql in forbidden:
        _refused(rls.app, A, sql)
    with as_tenant(rls.app, A) as conn:
        assert conn.execute(text("SELECT count(*) FROM tenants")).scalar_one() == 1  # its own row: it can read, not change


@needs_pg
def test_a_login_without_delete_cannot_delete_but_can_still_read_and_write_its_own_rows(rls):
    _refused(rls.prod, A, "DELETE FROM tasks WHERE tenant_id = :t", {"t": A})
    with as_tenant(rls.prod, A) as conn:
        assert conn.execute(text("UPDATE tasks SET title = title WHERE tenant_id = :t"), {"t": A}).rowcount == 2


@needs_pg
def test_every_tenant_table_has_row_security_enabled_forced_and_one_tenant_policy(rls):
    assert {"patients", "tasks", "drafts", "alerts", "timeline_events", "audit_entries", "user_sessions",
            "stored_files", "users", "documents"} <= set(rls.tables)
    policy = "((tenant_id)::text = current_setting('app.tenant_id'::text, true))"
    with rls.admin.connect() as conn:
        assert rls_problems(conn) == []
        rows = conn.execute(text("""
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   array_agg(pg_get_expr(p.polqual, p.polrelid) ORDER BY p.polname),
                   array_agg(pg_get_expr(p.polwithcheck, p.polrelid) ORDER BY p.polname),
                   array_agg(p.polcmd), array_agg(p.polpermissive)
            FROM pg_class c LEFT JOIN pg_policy p ON p.polrelid = c.oid
            WHERE c.relname = ANY(:tables) AND c.relnamespace = 'public'::regnamespace GROUP BY 1, 2, 3"""), {"tables": rls.tables}).all()
        assert len(rows) == len(rls.tables)
        for name, enabled, forced, using, check, cmd, permissive in rows:
            assert (enabled, forced) == (True, True), name
            assert (using, check, cmd, permissive) == ([policy], [policy], ["*"], [True]), name  # one policy, reads and writes
        tenants = conn.execute(text("""
            SELECT relrowsecurity, relforcerowsecurity,
                   (SELECT array_agg(pg_get_expr(polqual, polrelid)) FROM pg_policy WHERE polrelid = c.oid),
                   (SELECT array_agg(pg_get_expr(polwithcheck, polrelid)) FROM pg_policy WHERE polrelid = c.oid)
            FROM pg_class c WHERE relname = 'tenants' AND relnamespace = 'public'::regnamespace""")).one()
        same_row = "((id)::text = current_setting('app.tenant_id'::text, true))"
        assert tenants == (True, True, [same_row], [same_row])  # tenants is keyed by id, so its policy names id
        # No function runs with its owner's rights (which would step round the policy), and every view uses the caller's.
        assert conn.execute(text("SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND prosecdef")).scalar_one() == 0
        insecure = conn.execute(text("""
            SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'v'
              AND NOT coalesce(reloptions @> ARRAY['security_invoker=true'], false)""")).all()
        assert insecure == []


@needs_pg
def test_the_policy_check_itself_reports_each_way_a_table_can_be_left_open(rls):
    def probe(conn):
        return [p for p in rls_problems(conn) if "zz_probe" in p]

    with rls.admin.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("CREATE TABLE zz_probe (tenant_id varchar(32) NOT NULL)"))
            assert probe(conn) == ["table zz_probe: row-level security is off"]
            conn.execute(text("ALTER TABLE zz_probe ENABLE ROW LEVEL SECURITY"))
            assert probe(conn) == ["table zz_probe: row-level security is not forced"]
            conn.execute(text("ALTER TABLE zz_probe FORCE ROW LEVEL SECURITY"))
            assert probe(conn) == ["table zz_probe: row-level security is missing its tenant policy"]
            conn.execute(text("CREATE POLICY p ON zz_probe USING (true) WITH CHECK (true)"))
            assert probe(conn) == ["table zz_probe: row-level security is missing its tenant policy"]  # not a tenant policy
            conn.execute(text("DROP POLICY p ON zz_probe"))
            conn.execute(text("CREATE POLICY p ON zz_probe USING (tenant_id = current_setting('app.tenant_id', true)) "
                              "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"))
            assert probe(conn) == []
        finally:
            tx.rollback()
        assert any("superuser" in p or "owns" in p for p in role_problems(conn))  # the owner login is flagged


@needs_pg
def test_a_login_with_bypassrls_really_does_see_every_hospital_and_the_check_reports_it(rls):
    """Why the login matters: the same query as a BYPASSRLS login ignores the policy. (Needs a superuser to set up.)"""
    with rls.admin.connect() as conn:
        if not conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar_one():
            pytest.skip("needs a superuser to create a BYPASSRLS login")
    role = f"mb_rls_bad_{secrets.token_hex(4)}"
    with rls.admin.begin() as conn:
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN BYPASSRLS PASSWORD '{rls.password}'"))
        conn.execute(text(f'GRANT SELECT ON tasks TO "{role}"'))
    try:
        with as_tenant(rls.login(role), None) as conn:  # no tenant named, yet every row is there
            assert _count(conn, "tasks") >= 4
            assert any("BYPASSRLS" in p for p in role_problems(conn))
    finally:
        with rls.admin.begin() as conn:
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))


# ---------------------------------------------------------------- tenants: each hospital sees only its own row
@needs_pg
def test_a_hospital_sees_only_its_own_tenant_row(rls):
    for tenant, expected in ((A, [A]), (B, [B]), (None, []), ("", []), ("no_such_hospital", []), ("rls_hospital_a ", [])):
        for engine in (rls.app, rls.prod):
            with as_tenant(engine, tenant) as conn:
                assert [r[0] for r in conn.execute(text("SELECT id FROM tenants"))] == expected, tenant
    with as_tenant(rls.prod, settings.tenant_id) as conn:  # how the app resolves its own hospital (is_production_tenant)
        assert conn.execute(text("SELECT environment FROM tenants WHERE id = :t"), {"t": settings.tenant_id}).scalar_one() in {"demo", "production"}
    with as_tenant(rls.prod, A) as conn:  # and cannot find another hospital by name
        assert conn.execute(text("SELECT environment FROM tenants WHERE id = :t"), {"t": B}).first() is None


@needs_pg
def test_even_with_write_rights_a_hospital_cannot_touch_another_tenant_row(rls):
    with as_tenant(rls.wide, A) as conn:
        assert conn.execute(text("UPDATE tenants SET environment = 'production' WHERE id = :b"), {"b": B}).rowcount == 0
        assert conn.execute(text("DELETE FROM tenants WHERE id = :b"), {"b": B}).rowcount == 0
    _refused(rls.wide, A, "UPDATE tenants SET id = :b WHERE id = :a", {"a": A, "b": B}, rls=True)  # renaming itself into another
    for tenant in (A, None):  # creating a hospital, or a copy of another
        _refused(rls.wide, tenant, "INSERT INTO tenants (id, name, timezone, environment) VALUES (:b, 'x', 'Asia/Kolkata', 'demo')", {"b": B}, rls=True)
    _refused(rls.wide, A, "INSERT INTO tenants (id, name, timezone, environment) VALUES ('rls_hospital_c', 'x', 'Asia/Kolkata', 'demo')", rls=True)
    with rls.admin.connect() as conn:
        assert sorted(r[0] for r in conn.execute(text("SELECT id FROM tenants WHERE id IN (:a, :b, 'rls_hospital_c')"), {"a": A, "b": B})) == [A, B]
        assert conn.execute(text("SELECT environment FROM tenants WHERE id = :b"), {"b": B}).scalar_one() == "demo"
    # The runtime logins have no write privilege on tenants at all (only the owner changes a hospital's environment).
    for engine in (rls.app, rls.prod):
        _refused(engine, A, "UPDATE tenants SET environment = 'production' WHERE id = :a", {"a": A})


@needs_pg
def test_shared_reference_tables_hold_only_shared_non_patient_data_and_are_read_only(rls):
    shared = {"concepts": {"id", "kind", "display", "norm_key", "code_system", "code"},
              "concept_aliases": {"norm_key", "kind", "concept_id"},
              "concept_relations": {"concept_id", "relation", "target_concept_id", "detail"},
              "contradiction_rules": {"code", "version", "severity", "description", "replaces"}}
    with rls.admin.connect() as conn:
        not_tenant_owned = {r[0] for r in conn.execute(text("""
            SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
              AND NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)"""))}
        assert not_tenant_owned == set(shared) | {"tenants", "alembic_version"}  # a new unscoped table must be decided on, here
        for table, allowed in shared.items():  # vocabulary, drug facts and rule descriptions: no patient, user, visit or hospital column
            columns = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table})}
            assert columns == allowed, (table, columns ^ allowed)
    for engine in (rls.app, rls.prod):
        for table in shared:
            with as_tenant(engine, A) as conn:
                assert _count(conn, table) >= 0  # readable
            _refused(engine, A, f'DELETE FROM "{table}"')
            _refused(engine, A, f'UPDATE "{table}" SET {"code" if table == "contradiction_rules" else "kind" if table == "concept_aliases" else "relation" if table == "concept_relations" else "display"} = NULL')
            _refused(engine, A, f'INSERT INTO "{table}" DEFAULT VALUES')
        _refused(engine, A, "SELECT count(*) FROM alembic_version")


# ---------------------------------------------------------------- the production login has no DELETE
@needs_pg
def test_the_production_login_has_no_delete_or_truncate_and_the_demo_login_does(rls):
    for engine, expected in ((rls.prod, []), (rls.app, "DELETE or TRUNCATE")):
        with as_tenant(engine, A) as conn:
            found = delete_problems(conn)
            assert (found == []) if expected == [] else (len(found) == 1 and expected in found[0])
            assert login_can_delete(Session(bind=conn)) is (expected != [])
    for table in rls.tables:
        _refused(rls.prod, A, f'DELETE FROM "{table}"')
        _refused(rls.prod, A, f'TRUNCATE "{table}"')


@needs_pg
def test_without_delete_the_app_neither_seeds_purges_nor_resets_and_ended_sessions_stay(rls, _client, monkeypatch):
    with rls.admin.begin() as conn:  # an ended session of hospital A, a year old, whose user exists
        conn.execute(text("INSERT INTO users (tenant_id, id, display_name, role) VALUES (:t, 'u_rls', 'Rls', 'senior_doctor')"), {"t": A})
        conn.execute(text("INSERT INTO user_sessions (tenant_id, id_hash, user_id, created_at, last_seen_at, expires_at) "
                          "VALUES (:t, decode(repeat('ab', 32), 'hex'), 'u_rls', '2020-01-01', '2020-01-01', '2020-01-02')"), {"t": A})
    try:
        monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, tenant_id=A))
        monkeypatch.setattr(auth, "settings", dataclasses.replace(settings, tenant_id=A))
        for engine, removed in ((rls.prod, 0), (rls.app, 1)):
            with sessionmaker(bind=engine, class_=TenantSession, autoflush=False, expire_on_commit=False)() as db:
                assert auth.delete_ended_sessions(db) == removed  # no DELETE: skipped quietly; with it: the row goes
            with rls.admin.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM user_sessions WHERE tenant_id = :t"), {"t": A}).scalar_one() == 1 - removed
        with rls.admin.connect() as conn:
            before = conn.execute(text("SELECT count(*) FROM tasks WHERE tenant_id = :t"), {"t": B}).scalar_one()
        # Hospital B has no demo patient: with DELETE the app would clear everything and seed the demo. Without it, nothing happens.
        monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, tenant_id=B))
        with sessionmaker(bind=rls.prod, class_=TenantSession, autoflush=False, expire_on_commit=False)() as db:
            ensure_seed(db)
        with rls.admin.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tasks WHERE tenant_id = :t"), {"t": B}).scalar_one() == before > 0
            assert conn.execute(text("SELECT count(*) FROM patients WHERE tenant_id = :t AND id = 'pat_ravi'"), {"t": B}).scalar_one() == 0
    finally:
        with rls.admin.begin() as conn:
            conn.execute(text("DELETE FROM user_sessions WHERE tenant_id = :t"), {"t": A})
            conn.execute(text("DELETE FROM users WHERE tenant_id = :t"), {"t": A})
    # The reset button answers a plain 403 for a production login, and nothing is deleted.
    monkeypatch.undo()
    monkeypatch.setattr(db_module, "SessionLocal", sessionmaker(bind=rls.prod, class_=TenantSession, autoflush=False, expire_on_commit=False))
    with rls.admin.connect() as conn:
        patients = conn.execute(text("SELECT count(*) FROM patients")).scalar_one()
    # (Not the `client` fixture: it resets the demo as the superuser, which would clear the hospitals set up above.)
    refused = _client.post("/api/demo/reset?mode=start", headers=user(ADMIN))
    assert refused.status_code == 403 and "demo database login" in refused.json()["detail"]
    with rls.admin.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM patients")).scalar_one() == patients


@needs_pg
def test_the_tenants_migration_steps_down_and_up_and_the_app_starts_on_it(rls, tmp_path):
    """0010 is forward-only history: it adds the policy and its downgrade removes exactly that; 0001-0009 are untouched."""
    name, url = f"mb_mig_{secrets.token_hex(5)}", None
    admin_url = make_url(settings.migration_database_url or settings.database_url)
    with rls.admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        url = admin_url.set(database=name).render_as_string(hide_password=False)
        env = {**os.environ, "DATABASE_URL": url, "MIGRATION_DATABASE_URL": "", "CLINICAL_PG_SCHEMA": "1", "UPLOADS_DIR": str(tmp_path)}
        backend = Path(__file__).resolve().parent.parent

        def alembic(*args):
            done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=backend, env=env, capture_output=True, text=True, timeout=180)
            assert done.returncode == 0, done.stderr[-1500:]

        def state():
            with create_engine(make_url(url), poolclass=NullPool).connect() as conn:
                return (conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
                        conn.execute(text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'tenants'")).one(),
                        conn.execute(text("SELECT count(*) FROM pg_policy WHERE polrelid = 'tenants'::regclass")).scalar_one())

        alembic("upgrade", "head")
        assert state() == ("0024_notice_after_failures", (True, True), 1)
        alembic("downgrade", "0009_user_sessions")  # steps back over 0016 (passkeys), 0015 (sessions, Phase 3), 0014 (auth Phase 2), 0013 (recent patients), 0012 (Phase 7), 0011 (Phase 5) and 0010
        assert state() == ("0009_user_sessions", (False, False), 0)
        alembic("upgrade", "head")
        assert state() == ("0024_notice_after_failures", (True, True), 1)
    finally:
        with rls.admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


# ---------------------------------------------------------------- reads: every table, lists and single records
@needs_pg
def test_each_hospital_reads_only_its_own_rows_in_every_table(rls):
    wrong = []
    with rls.admin.connect() as conn:
        seen_by_admin = {t: {x: _count(conn, t, x) for x in (A, B)} for t in rls.tables}
    assert seen_by_admin["tasks"] == {A: 2, B: 2} and seen_by_admin["patients"] == {A: 1, B: 1}  # the test is not vacuous
    for me, other in ((A, B), (B, A)):
        with as_tenant(rls.app, me) as conn:
            for table in rls.tables:
                own, foreign = _count(conn, table, me), conn.execute(
                    text(f'SELECT count(*) FROM "{table}" WHERE tenant_id <> :t'), {"t": me}).scalar_one()
                everything = _count(conn, table)
                if (own, foreign, everything) != (seen_by_admin[table][me], 0, seen_by_admin[table][me]):
                    wrong.append((me, table, own, foreign, everything))
                if _count(conn, table, other):
                    wrong.append((me, table, "reads the other hospital by name"))
    assert wrong == []


@needs_pg
@pytest.mark.parametrize("tenant", [None, "", "   ", "no_such_hospital", "RLS_HOSPITAL_A", "rls_hospital_a ", "%", "*",
                                    "rls_hospital_a' OR '1'='1", "rls_hospital_a\n"])
def test_a_missing_or_invalid_tenant_sees_nothing_in_any_table_or_view(rls, tenant):
    leaked = []
    with as_tenant(rls.app, tenant) as conn:
        for name in rls.tables + rls.views:
            if _count(conn, name):
                leaked.append(name)
    assert leaked == []


@needs_pg
def test_the_tenant_does_not_carry_over_to_the_next_transaction_on_a_pooled_connection(rls):
    one_connection = create_engine(rls.app.url, pool_size=1, max_overflow=0)
    try:
        with one_connection.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": A})
            assert _count(conn, "tasks") == 2
        with one_connection.begin() as conn:  # the same physical connection, no tenant named this time
            assert _count(conn, "tasks") == 0
    finally:
        one_connection.dispose()


@needs_pg
def test_list_and_single_record_queries_are_confined_to_the_hospital(rls):
    for me, mine, theirs, title in ((A, "tsk_only_a", "tsk_only_b", "Task of " + A), (B, "tsk_only_b", "tsk_only_a", "Task of " + B)):
        with as_tenant(rls.app, me) as conn:
            db = Session(bind=conn)
            assert {t.id for t in db.scalars(select(Task))} == {"tsk_rls", mine}                    # a list
            assert {t.tenant_id for t in db.scalars(select(Task))} == {me}
            assert [t.id for t in db.scalars(select(Task).where(Task.id == theirs))] == []           # a lookup by the other's id
            assert db.get(Task, {"tenant_id": B if me == A else A, "id": theirs}) is None            # ...by the full key
            assert db.get(Task, {"tenant_id": me, "id": mine}).title in {"Only A", "Only B"}
            shared = db.get(Task, {"tenant_id": me, "id": "tsk_rls"})                                # an id both hospitals use
            assert shared.title == title and shared.tenant_id == me
            joined = db.execute(select(Task.title, Patient.name).join(
                Patient, (Patient.tenant_id == Task.tenant_id) & (Patient.id == Task.patient_id)).order_by(Task.id)).all()
            assert {name for _, name in joined} == {f"Patient of {me}"} and len(joined) == 2         # a join
            assert [a.title for a in db.scalars(select(Alert))] == [f"Alert of {me}"]


# ---------------------------------------------------------------- writes: change, move and insert
@needs_pg
def test_no_table_lets_one_hospital_change_delete_or_insert_rows_of_another(rls):
    from app.db_roles import FIXED_TABLES

    no_update = {"audit_entries", *FIXED_TABLES}
    for table in rls.tables:
        # no login may UPDATE the audit trail (Phase 5) or UPDATE or DELETE the fixed MFA deadline (D-AZ-05):
        # refused by the grants before row security
        if table in no_update:
            _refused(rls.app, A, f'UPDATE "{table}" SET tenant_id = tenant_id WHERE tenant_id = :b', {"b": B})
        if table in FIXED_TABLES:
            _refused(rls.app, A, f'DELETE FROM "{table}" WHERE tenant_id = :b', {"b": B})
        with as_tenant(rls.app, A) as conn:
            if table not in no_update:
                assert conn.execute(text(f'UPDATE "{table}" SET tenant_id = tenant_id WHERE tenant_id = :b'), {"b": B}).rowcount == 0, table
            if table not in FIXED_TABLES:
                assert conn.execute(text(f'DELETE FROM "{table}" WHERE tenant_id = :b'), {"b": B}).rowcount == 0, table
        for tenant in (A, None, "no_such_hospital"):  # naming the other hospital on the new row, whoever we claim to be
            _refused(rls.app, tenant, f'INSERT INTO "{table}" (tenant_id) VALUES (:b)', {"b": B}, rls=True)
        # The same insert for our own hospital is stopped by the table's own rules instead (the policy lets it through).
        with pytest.raises(DBAPIError) as own:
            with as_tenant(rls.app, A) as conn:
                conn.execute(text(f'INSERT INTO "{table}" (tenant_id) VALUES (:a)'), {"a": A})
        assert "row-level security" not in str(own.value.orig), table


@needs_pg
def test_a_hospital_can_change_and_delete_its_own_rows_and_never_the_other_hospitals(rls):
    with as_tenant(rls.app, A, commit=True) as conn:
        assert conn.execute(text("UPDATE tasks SET title = 'Edited by A' WHERE id = 'tsk_rls'")).rowcount == 1  # not 2: B's has the same id
    with rls.admin.connect() as conn:
        titles = dict(conn.execute(text("SELECT tenant_id, title FROM tasks WHERE id = 'tsk_rls' AND tenant_id IN (:a, :b)"), {"a": A, "b": B}).all())
    assert titles == {A: "Edited by A", B: f"Task of {B}"}
    with as_tenant(rls.app, A, commit=True) as conn:  # put it back: the tests below read it
        conn.execute(text("UPDATE tasks SET title = :t WHERE id = 'tsk_rls'"), {"t": f"Task of {A}"})
    # Moving a row into the other hospital is refused, and the row stays where it was.
    _refused(rls.app, A, "UPDATE tasks SET tenant_id = :b WHERE id = 'tsk_only_a'", {"b": B}, rls=True)
    # A real insert of a new row is allowed for our own hospital and refused for the other.
    with as_tenant(rls.app, A, commit=True) as conn:
        db = Session(bind=conn)
        db.add(Task(id="tsk_new_a", patient_id="pat_rls", encounter_id="enc_rls", title="New", status="accepted", tenant_id=A))
        db.flush()
    with pytest.raises(DBAPIError) as refused:
        with as_tenant(rls.app, A) as conn:
            db = Session(bind=conn)
            db.add(Task(id="tsk_new_b", patient_id="pat_rls", encounter_id="enc_rls", title="Planted", status="accepted", tenant_id=B))
            db.flush()
    assert "row-level security" in str(refused.value.orig)
    with as_tenant(rls.app, A, commit=True) as conn:  # deletes reach only our own rows, even by an id both hospitals use
        assert conn.execute(text("DELETE FROM tasks WHERE id = 'tsk_new_a'")).rowcount == 1
    with rls.admin.connect() as conn:
        assert {r[0] for r in conn.execute(text("SELECT tenant_id || ':' || id FROM tasks WHERE tenant_id IN (:a, :b)"), {"a": A, "b": B})} == {
            f"{A}:tsk_rls", f"{A}:tsk_only_a", f"{B}:tsk_rls", f"{B}:tsk_only_b"}


# ---------------------------------------------------------------- the app's own code on that login
@needs_pg
def test_the_apps_session_sets_the_tenant_on_the_restricted_login(rls, monkeypatch):
    sessions = sessionmaker(bind=rls.app, class_=TenantSession, autoflush=False, expire_on_commit=False)
    for tenant, other in ((A, B), (B, A)):
        monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, tenant_id=tenant))
        with sessions() as db:
            assert {t.tenant_id for t in db.scalars(select(Task))} == {tenant}
            assert db.get(Task, "tsk_rls").title == f"Task of {tenant}"   # an id-only lookup is keyed on the tenant
            assert db.get(Task, "tsk_only_" + other[-1]) is None
    with Session(bind=rls.app) as plain:  # a session that never names a tenant
        assert list(plain.scalars(select(Task))) == [] and list(plain.scalars(select(Patient))) == []
    monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, tenant_id="no_such_hospital"))
    with sessions() as db:
        assert list(db.scalars(select(Task))) == [] and db.get(Task, "tsk_rls") is None


@needs_pg
def test_start_up_refuses_a_login_that_could_bypass_row_security_in_production(rls, monkeypatch, caplog):
    production = dataclasses.replace(settings, medibytes_env="production")
    monkeypatch.setattr(db_module, "settings", production)
    monkeypatch.setattr(db_module, "engine", rls.prod)
    db_module._check_database_security()  # the restricted login without DELETE passes
    monkeypatch.setattr(db_module, "engine", rls.app)
    with pytest.raises(RuntimeError, match="DELETE or TRUNCATE"):  # a login that can delete is not a production login
        db_module._check_database_security()
    monkeypatch.setattr(db_module, "engine", rls.admin)
    with pytest.raises(RuntimeError, match="Refusing to start") as refused:
        db_module._check_database_security()
    assert "postgresql" not in str(refused.value) and "://" not in str(refused.value)  # no connection string in it
    monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, medibytes_env="development"))
    with caplog.at_level("WARNING", logger="medibytes.db"):
        db_module._check_database_security()  # elsewhere it is logged, not fatal
    assert "Database security" in caplog.text
