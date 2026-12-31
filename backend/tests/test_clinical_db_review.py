"""Review fixes for the clinical PostgreSQL foundation.

The first group runs on every database. The clinical group needs TEST_CLINICAL_SCHEMA=1 against
PostgreSQL (the CI "Clinical schema app smoke tests" step) and is skipped elsewhere.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sqlite3
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db as db_module
from app.config import settings
from app.dates import HOSPITAL_TIMEZONE

BACKEND_DIR = Path(__file__).resolve().parents[1]
PG = SimpleNamespace(name="postgresql")
clinical = pytest.mark.skipif(not settings.clinical_pg_schema, reason="needs the clinical PostgreSQL schema")


# ---------------------------------------------------------------- every database
def test_a_relative_uploads_dir_stores_paths_relative_to_it(tmp_path, monkeypatch):
    """With UPLOADS_DIR=uploads a legacy path 'uploads/x.pdf' is stored as the key 'x.pdf'."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db_module, "settings", replace(settings, clinical_pg_schema=True, uploads_dir=Path("uploads")))
    column = db_module.RelativeFilePath()
    stored = column.process_bind_param("uploads/ab12_scan.pdf", PG)
    assert stored == "ab12_scan.pdf"
    # A value already relative to UPLOADS_DIR, and an absolute one inside it, store the same way.
    assert column.process_bind_param("ab12_scan.pdf", PG) == "ab12_scan.pdf"
    assert column.process_bind_param(str(tmp_path / "uploads" / "ab12_scan.pdf"), PG) == "ab12_scan.pdf"
    with pytest.raises(ValueError):
        column.process_bind_param(str(tmp_path / "elsewhere.pdf"), PG)
    with pytest.raises(ValueError):
        column.process_bind_param("../elsewhere.pdf", PG)


def test_naive_times_are_hospital_wall_time_in_postgresql():
    column = db_module.ClinicalDateTime()
    bound = column.process_bind_param(datetime(2026, 10, 19, 6, 0), PG)
    assert bound.tzinfo == HOSPITAL_TIMEZONE
    assert column.process_result_value(bound, PG) == datetime(2026, 10, 19, 6, 0)
    assert not hasattr(settings, "tenant_timezone")  # one source: dates.HOSPITAL_TIMEZONE


def _migrate_tool():
    spec = importlib.util.spec_from_file_location("migrate_sqlite_under_test", BACKEND_DIR / "tools" / "migrate_sqlite.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_reports_intake_captures_attached_to_a_missing_patient(tmp_path, monkeypatch):
    """The orphan check must see intake_captures (loaded from meta.json), and the report's folder may not exist yet."""
    tool = _migrate_tool()
    # read_sqlite_snapshot rewrites these for itself; setenv makes monkeypatch put them back afterwards.
    monkeypatch.setenv("DATABASE_URL", os.environ["DATABASE_URL"])
    monkeypatch.setenv("CLINICAL_PG_SCHEMA", os.environ.get("CLINICAL_PG_SCHEMA", "0"))
    source = tmp_path / "source.db"
    sqlite3.connect(source).close()  # no app tables: no patients at all
    uploads = tmp_path / "uploads"
    capture = uploads / "intake" / "itk_0123456789ab"
    capture.mkdir(parents=True)
    (capture / "meta.json").write_text(json.dumps({
        "id": "itk_0123456789ab", "kind": "document", "filename": "scan.pdf", "mime": "application/pdf",
        "path": None, "status": "attached", "attached_to": "pat_anita",
    }), encoding="utf-8")
    report = tmp_path / "reports" / "nested" / "migration-report.json"
    with pytest.raises(RuntimeError, match="orphan"):
        tool.migrate(source, "postgresql+psycopg://unused/db", uploads, "demo_hospital", report, dry_run=True)
    orphans = json.loads(report.read_text(encoding="utf-8"))["orphans"]
    assert {"table": "intake_captures", "row_id": "itk_0123456789ab", "field": "patient_id", "missing_id": "pat_anita"} in orphans


# ---------------------------------------------------------------- clinical PostgreSQL schema
@clinical
def test_restart_keeps_an_admins_changes_to_seeded_staff(client):
    from app.models import StaffUser
    from app.services import identity

    with db_module.SessionLocal() as db:
        row = db.get(StaffUser, "u_kiran")
        row.is_active, row.display_name = False, "Dr. Kiran Patel (left)"
        db.commit()
    try:
        identity.seed_database_users()  # what every startup runs
        identity.load_database_users()
        with db_module.SessionLocal() as db:
            row = db.get(StaffUser, "u_kiran")
            assert (row.is_active, row.display_name) == (False, "Dr. Kiran Patel (left)")
        assert "u_kiran" not in identity.DIRECTORY
    finally:
        with db_module.SessionLocal() as db:
            row = db.get(StaffUser, "u_kiran")
            row.is_active, row.display_name = True, "Dr. Kiran Patel"
            db.commit()
        identity.load_database_users()


@clinical
def test_staff_load_in_a_fixed_order_whatever_the_table_returns(client):
    """Starter staff first in their usual order, then staff added later by name: the table has no order."""
    from app.models import StaffUser
    from app.services import identity

    added = [("u_zz_late", "Aaron Added"), ("u_aa_early", "Zoe Added")]
    with db_module.SessionLocal() as db:
        for user_id, name in added:
            db.add(StaffUser(tenant_id=settings.tenant_id, id=user_id, display_name=name, role="nurse",
                             is_person=True, is_active=True))
        db.commit()
    try:
        identity.load_database_users()
        assert [u.id for u in identity.USERS] == ["u_meera", "u_arjun", "u_kiran", "u_anita", "u_zz_late", "u_aa_early"]
        assert identity.TASK_ASSIGNEES["nurse"].id == "u_aa_early"  # the last nurse in that fixed order, every time
    finally:
        with db_module.SessionLocal() as db:
            for user_id, _ in added:
                db.delete(db.get(StaffUser, user_id))
            db.commit()
        identity.load_database_users()


@clinical
def test_reviewing_a_lab_twice_records_one_review_and_a_true_audit_entry(client):
    from app.models import AuditEntry, TimelineEvent

    lab = "evt_seed_lab_creatinine"
    first = client.post(f"/api/labs/{lab}/review")
    second = client.post(f"/api/labs/{lab}/review")
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json()["event"]["payload"]["review_status"] == "reviewed"
    assert second.json()["event"]["payload"]["review_status"] == "reviewed"
    with db_module.SessionLocal() as db:
        reviews = [e for e in db.scalars(select(TimelineEvent).where(TimelineEvent.type == "result_review"))
                   if (e.payload or {}).get("reviewed_event_id") == lab]
        audits = list(db.scalars(select(AuditEntry).where(AuditEntry.action == "lab_reviewed", AuditEntry.entity_id == lab)))
    assert len(reviews) == 1
    assert len(audits) == 1
    assert audits[0].after["review_status"] == "reviewed"
    assert audits[0].before.get("review_status") != "reviewed"


@clinical
def test_running_migrations_inside_the_app_keeps_existing_loggers():
    from app.db_migrations import upgrade_clinical_schema

    existing = logging.getLogger("app.background")
    root_handlers = list(logging.getLogger().handlers)
    upgrade_clinical_schema()
    assert existing.disabled is False
    assert logging.getLogger("uvicorn.error").disabled is False
    assert logging.getLogger().handlers == root_handlers


@clinical
def test_migration_tool_refuses_a_database_that_already_holds_a_tenant(client):
    """Counting rows does not work under FORCE ROW LEVEL SECURITY (other tenants read as 0 rows)."""
    tool = _migrate_tool()
    with pytest.raises(RuntimeError, match="already holds tenant"):
        tool._require_empty_target(settings.migration_database_url or settings.database_url)  # an owner-level check


@clinical
def test_workers_starting_together_on_an_empty_database_all_start(tmp_path):
    """init_db migrates and seeds in every worker; the advisory lock makes them take turns."""
    import psycopg

    owner_url = settings.migration_database_url or settings.database_url  # creating a database is an owner task
    admin = owner_url.replace("postgresql+psycopg://", "postgresql://", 1)
    name = f"mb_init_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(f'CREATE DATABASE "{name}"')
    try:
        url = owner_url.rsplit("/", 1)[0] + "/" + name
        env = {**os.environ, "DATABASE_URL": url, "MIGRATION_DATABASE_URL": "", "CLINICAL_PG_SCHEMA": "1", "UPLOADS_DIR": str(tmp_path)}
        code = "from app.db import init_db; init_db()"
        workers = [subprocess.Popen([sys.executable, "-c", code], cwd=BACKEND_DIR, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(4)]
        results = [(w.wait(timeout=180), w.stdout.read()) for w in workers]
        assert all(rc == 0 for rc, _ in results), [out[-2000:] for rc, out in results if rc]
        with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://", 1)) as connection:
            assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0024_notice_after_failures"
            assert connection.execute("SELECT count(*) FROM tenants").fetchone()[0] == 1
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
