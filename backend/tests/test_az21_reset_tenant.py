"""Authorization AZ-21: the demo reset and patient purge delete only this hospital's rows, by an explicit
tenant filter, not by row-level security alone.

A second hospital's rows are written with the owner (migration) login, which row-level security does not
stop, so the check holds even where nothing else would protect them: PostgreSQL without the clinical schema
(plain mode, no RLS) as well as the clinical schema and the restricted application login. SQLite has one
hospital and no tenant column, so it is skipped there.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import settings
from app.db import SessionLocal
from app.models import Encounter, Patient

from .helpers import ADMIN, SENIOR

OTHER = "az21_other_hospital"
PG = settings.database_url.startswith("postgresql")
pytestmark = pytest.mark.skipif(not PG, reason="SQLite has one hospital and no tenant column")


def _owner():
    return create_engine(settings.migration_database_url or settings.database_url, poolclass=NullPool)


def _as(conn, tenant: str) -> None:
    conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


def _ids(owner, tenant: str, table: str) -> set[str]:
    with owner.begin() as conn:
        _as(conn, tenant)
        return {r[0] for r in conn.execute(text(f"SELECT id FROM {table} WHERE tenant_id = :t"), {"t": tenant})}


@pytest.fixture()
def other_hospital(_client):  # _client: the app has started, so the schema exists
    owner = _owner()
    with owner.begin() as conn:
        _as(conn, OTHER)
        if conn.execute(text("SELECT to_regclass('public.tenants')")).scalar() is not None:
            conn.execute(text("INSERT INTO tenants (id, name, environment) VALUES (:t, 'AZ-21 other hospital', 'demo') "
                              "ON CONFLICT (id) DO NOTHING"), {"t": OTHER})
        with Session(bind=conn) as db:
            db.add(Patient(tenant_id=OTHER, id="pat_az21_other", mrn="AZ21-OTHER", name="Other Hospital Patient",
                           age=40, sex="Female", allergies=[], problems=[]))
            db.flush()
            db.add(Encounter(tenant_id=OTHER, id="enc_az21_other", patient_id="pat_az21_other", kind="IPD", ward="W",
                             bed="1", admitted_at=datetime(2026, 10, 10, 8, 0), status="active"))
            db.flush()
    try:
        yield owner
    finally:
        with owner.begin() as conn:
            _as(conn, OTHER)
            conn.execute(text("DELETE FROM encounters WHERE tenant_id = :t"), {"t": OTHER})
            conn.execute(text("DELETE FROM patients WHERE tenant_id = :t"), {"t": OTHER})
            if conn.execute(text("SELECT to_regclass('public.tenants')")).scalar() is not None:
                conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": OTHER})
        owner.dispose()


def test_the_demo_reset_keeps_another_hospitals_rows(_client, other_hospital):
    owner = other_hospital
    with SessionLocal() as db:  # an extra patient of this hospital, which the reset must remove
        db.add(Patient(id="pat_az21_own", mrn="AZ21-OWN", name="Own Extra Patient", age=50, sex="Male",
                       allergies=[], problems=[]))
        db.commit()
    assert "pat_az21_own" in _ids(owner, settings.tenant_id, "patients")

    _client.headers["X-User-Id"] = ADMIN
    try:
        assert _client.post("/api/demo/reset?mode=rehearsal").status_code == 200
    finally:
        _client.headers["X-User-Id"] = SENIOR

    assert _ids(owner, OTHER, "patients") == {"pat_az21_other"}
    assert _ids(owner, OTHER, "encounters") == {"enc_az21_other"}
    own = _ids(owner, settings.tenant_id, "patients")
    assert "pat_az21_own" not in own and "pat_ravi" in own  # this hospital's reset still works


def test_purging_patients_never_touches_another_hospital(_client, other_hospital):
    from app.seed import purge_patients_except

    owner = other_hospital
    with SessionLocal() as db:
        db.add(Patient(id="pat_az21_own", mrn="AZ21-OWN", name="Own Extra Patient", age=50, sex="Male",
                       allergies=[], problems=[]))
        db.commit()
        gone = purge_patients_except(db, {"pat_ravi"})
        assert "pat_az21_own" in gone and "pat_az21_other" not in gone
    assert _ids(owner, OTHER, "patients") == {"pat_az21_other"}
    assert _ids(owner, OTHER, "encounters") == {"enc_az21_other"}
