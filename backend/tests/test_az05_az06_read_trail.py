"""Authorization Phase 5: the patient read trail (AZ-06, D-AZ-09) and the break-glass review queue (AZ-05, D-AZ-15).

Every staff request that names a patient adds one patient_reads row per person, patient, route and minute, with the
break-glass declaration in force. The trail never blocks a request, keeps no IP or User-Agent, and outlives a purged
patient. The Admin reviews each break-glass declaration once, within 24 hours, and sees the reads made under it.
Care-team enforcement (AZ-01) is deferred: nobody is refused by any of this.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text

import app.routes.care_team as care_team_routes
from app.config import settings
from app.db import SessionLocal, engine, utcnow
from app.models import AuditEntry, BreakGlassAccess, PatientRead
from app.services import care_team, read_trail, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

RAVI = "pat_ravi"
TIMELINE = f"/api/patients/{RAVI}/timeline"
PG = settings.database_url.startswith("postgresql")


def _mode(monkeypatch, value="log"):
    changed = dataclasses.replace(settings, care_team_mode=value)
    monkeypatch.setattr(care_team, "settings", changed)
    monkeypatch.setattr(care_team_routes, "settings", changed)


@pytest.fixture(autouse=True)
def _fresh(client):
    security_events.reset()
    with SessionLocal() as db:
        db.execute(text("DELETE FROM break_glass_access"))
        db.commit()
    yield


@pytest.fixture()
def lines():
    grabbed: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [json.loads(line) for line in grabbed]
    security_events.log.removeHandler(handler)


@pytest.fixture()
def own_minute(monkeypatch):
    """One fixed minute that no other test reads in. The test clock restarts at the same time for every test and the
    trail keeps one row per minute, so a read by an earlier test would otherwise hide the row a test counts."""
    minute = utcnow() - timedelta(days=1)
    monkeypatch.setattr("app.db.utcnow", lambda: minute)  # read_trail.record looks it up for each read


def reads(who: str, patient: str = RAVI) -> list[PatientRead]:
    with SessionLocal() as db:
        return list(db.scalars(select(PatientRead).where(PatientRead.user_id == who, PatientRead.patient_id == patient)))


def test_opening_a_patient_record_adds_one_row_per_route_and_minute(client, own_minute):
    before = {(r.route, r.read_at) for r in reads(NURSE)}
    for _ in range(3):
        assert client.get(TIMELINE, headers=user(NURSE)).status_code == 200
    added = [r for r in reads(NURSE) if (r.route, r.read_at) not in before]
    assert [r.route for r in added] == ["GET /api/patients/{patient_id}/timeline"]  # the template, never the path
    assert added[0].read_at.second == 0 and added[0].read_at.microsecond == 0 and added[0].break_glass_id == ""
    assert client.get(f"/api/patients/{RAVI}/state", headers=user(NURSE)).status_code == 200
    assert {r.route for r in reads(NURSE)} >= {"GET /api/patients/{patient_id}/timeline",
                                               "GET /api/patients/{patient_id}/state"}


@pytest.mark.parametrize("who", [ADMIN, SENIOR, JUNIOR, NURSE])
def test_every_role_is_on_the_trail_and_the_header_patient_counts(client, own_minute, who):
    before = len(reads(who))
    assert client.get("/api/alerts", headers={**user(who), "X-Patient-Id": RAVI}).status_code == 200
    assert len(reads(who)) == before + 1


def test_hospital_level_routes_and_the_care_team_routes_are_not_reads(client):
    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(PatientRead))
    headers = {k: v for k, v in user(ADMIN).items()}
    assert client.get("/api/hospital/dashboard", headers=headers).status_code == 200
    assert client.get("/api/care-team/review", headers=headers).status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(PatientRead)) == before


def test_a_trail_failure_never_blocks_the_read_and_is_logged_without_the_patient(client, monkeypatch, lines):
    def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(read_trail, "_insert", broken)
    assert client.get(TIMELINE, headers=user(JUNIOR)).status_code == 200
    [event] = [e for e in lines() if e["event"] == "read_trail_failed"]
    assert event["account"] == JUNIOR and RAVI not in json.dumps(event)


def test_reads_under_break_glass_name_the_declaration(client, monkeypatch):
    _mode(monkeypatch)
    declared = client.post(f"/api/care-team/break-glass/{RAVI}", json={"reason": "Cardiac arrest call on Ward 4B"},
                           headers=user(JUNIOR))
    assert declared.status_code == 200, declared.text
    assert client.get(TIMELINE, headers=user(JUNIOR)).status_code == 200
    with SessionLocal() as db:
        access = db.scalars(select(BreakGlassAccess)).one()
    assert access.id in {r.break_glass_id for r in reads(JUNIOR)}


def test_the_admin_review_queue_lists_every_declaration_with_its_reads_and_flags_overdue(client, monkeypatch):
    _mode(monkeypatch)
    for who in (JUNIOR, NURSE):
        assert client.post(f"/api/care-team/break-glass/{RAVI}", json={"reason": "Night cover emergency, bed 12"},
                           headers=user(who)).status_code == 200
    client.get(TIMELINE, headers=user(JUNIOR))
    with SessionLocal() as db:
        old = db.scalars(select(BreakGlassAccess).where(BreakGlassAccess.user_id == NURSE)).one()
        old.started_at, old.expires_at = utcnow() - timedelta(hours=30), utcnow() - timedelta(hours=29)
        db.commit()
    body = client.get("/api/care-team/review", headers=user(ADMIN)).json()
    assert body["review_hours"] == 24
    queue = {row["user_id"]: row for row in body["break_glass"]}
    assert set(queue) == {JUNIOR, NURSE}
    assert queue[NURSE]["overdue"] is True and queue[JUNIOR]["overdue"] is False
    assert queue[JUNIOR]["reason"] == "Night cover emergency, bed 12" and queue[JUNIOR]["reviewed_at"] is None
    assert {r["route"] for r in queue[JUNIOR]["reads"]} == {"GET /api/patients/{patient_id}/timeline"}
    for who in (SENIOR, JUNIOR, NURSE):
        assert client.get("/api/care-team/review", headers=user(who)).status_code == 403


def test_the_admin_reviews_a_declaration_once_and_it_is_audited(client, monkeypatch):
    _mode(monkeypatch)
    client.post(f"/api/care-team/break-glass/{RAVI}", json={"reason": "Cardiac arrest call on Ward 4B"},
                headers=user(JUNIOR))
    with SessionLocal() as db:
        access_id = db.scalars(select(BreakGlassAccess.id)).one()
    url = f"/api/care-team/break-glass/{access_id}/review"
    for who in (SENIOR, JUNIOR, NURSE):
        assert client.post(url, headers=user(who)).status_code == 403
    done = client.post(url, headers=user(ADMIN))
    assert done.status_code == 200 and done.json()["reviewed_by"] == ADMIN
    assert client.post(url, headers=user(ADMIN)).status_code == 409
    assert client.post("/api/care-team/break-glass/bg_nobody/review", headers=user(ADMIN)).status_code == 404
    with SessionLocal() as db:
        audit = db.scalars(select(AuditEntry).where(AuditEntry.action == "break_glass_reviewed")).one()
        assert audit.entity_id == access_id and audit.patient_id == RAVI and audit.meta["declared_by"] == JUNIOR
    [row] = client.get("/api/care-team/review", headers=user(ADMIN)).json()["break_glass"]
    assert row["reviewed_by"] == ADMIN and row["overdue"] is False


def test_nobody_reviews_their_own_declaration(client, monkeypatch):
    with SessionLocal() as db:
        db.add(BreakGlassAccess(id="bg_self", user_id=ADMIN, patient_id=RAVI, reason="Configured as care-team role",
                                started_at=utcnow(), expires_at=utcnow() + timedelta(minutes=30)))
        db.commit()
    assert client.post("/api/care-team/break-glass/bg_self/review", headers=user(ADMIN)).status_code == 403


@pytest.mark.skipif(PG, reason="SQLite: the purge rule is shown here; on PostgreSQL the login cannot delete reads at all (test below)")
def test_purging_a_patient_keeps_their_read_trail(client):
    from app.seed import KEPT_ON_PURGE

    assert "patient_reads" in KEPT_ON_PURGE
    from app.models import Patient
    from app.seed import purge_patients_except

    with SessionLocal() as db:
        keep = set(db.scalars(select(Patient.id)))
        db.add(Patient(id="pat_gone", mrn="MRN-GONE", name="Test Gone", age=40, sex="F"))
        db.add(PatientRead(user_id=NURSE, patient_id="pat_gone", route="GET /api/patients/{patient_id}",
                           read_at=utcnow().replace(second=0, microsecond=0)))
        db.commit()
    with SessionLocal() as db:
        assert purge_patients_except(db, keep) == ["pat_gone"]
    assert len(reads(NURSE, "pat_gone")) == 1


@pytest.mark.skipif(not (PG and settings.clinical_pg_schema), reason="patient_reads grants exist in the clinical schema")
def test_the_application_login_can_only_add_reads():
    from app.db_roles import rollout_problems

    with engine.connect() as conn:
        superuser = conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar()
        problems = rollout_problems(conn)
    if superuser:  # clinical test mode: reported, and production refuses such a login
        assert any("can UPDATE patient_reads" in p for p in problems)
        return
    assert problems == []
    for statement in ("UPDATE patient_reads SET route = 'x'", "DELETE FROM patient_reads", "TRUNCATE patient_reads"):
        with pytest.raises(Exception), engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
            conn.execute(text(statement))


def test_reads_after_break_glass_expires_are_no_longer_linked_to_it(client, monkeypatch):
    _mode(monkeypatch)
    client.post(f"/api/care-team/break-glass/{RAVI}", json={"reason": "Cardiac arrest call on Ward 4B"},
                headers=user(NURSE))
    with SessionLocal() as db:
        access = db.scalars(select(BreakGlassAccess)).one()
        access.started_at, access.expires_at = utcnow() - timedelta(hours=2), utcnow() - timedelta(hours=1)
        db.commit()
        expired = access.id
    assert client.get(f"/api/patients/{RAVI}/state", headers=user(NURSE)).status_code == 200  # never refused
    latest = max(reads(NURSE), key=lambda r: r.read_at)
    assert latest.break_glass_id == "" and expired not in {r.break_glass_id for r in reads(NURSE)}


@pytest.mark.skipif(not PG, reason="row locks: PostgreSQL only (SQLite serialises writers)")
def test_two_admins_reviewing_at_once_record_one_review(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.services import identity

    with SessionLocal() as db:
        db.add(BreakGlassAccess(id="bg_race", user_id=NURSE, patient_id=RAVI, reason="Night cover emergency, bed 12",
                                started_at=utcnow(), expires_at=utcnow() + timedelta(minutes=30)))
        db.commit()

    def review(_):
        with SessionLocal() as db:
            try:
                return care_team.review_break_glass(db, "bg_race", identity.DIRECTORY[ADMIN]) is not None
            except care_team.AlreadyReviewed:
                return False

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(review, range(4)))
    assert outcomes.count(True) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AuditEntry).where(
            AuditEntry.action == "break_glass_reviewed", AuditEntry.entity_id == "bg_race")) == 1
