"""Phase 4, task 3: care-team access, LOG ONLY (services/care_team.py, routes/care_team.py, app/care_team.py).

Assignments (patient, encounter, ward; cross-cover; time-limited), break-glass with a reason, would-be denials
recorded for review. Nobody is ever refused by these rules; the existing 403/404 behaviour is unchanged.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import timedelta

import pytest
from sqlalchemy import text

import app.routes.care_team as care_team_routes
from app import care_team as care_team_cli
from app.config import settings, startup_problems
from app.db import SessionLocal, utcnow
from app.models import AuditEntry, BreakGlassAccess, CareTeamAssignment, CareTeamObservation
from app.services import care_team, security_events

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

RAVI, RECORD = "pat_ravi", "/api/patients/pat_ravi/timeline"


def mode(monkeypatch, value="log", **more):
    changed = dataclasses.replace(settings, care_team_mode=value, **more)
    monkeypatch.setattr(care_team, "settings", changed)
    monkeypatch.setattr(care_team_routes, "settings", changed)


@pytest.fixture(autouse=True)
def _fresh(client):
    security_events.reset()
    with SessionLocal() as db:
        for table in ("care_team_observations", "break_glass_access", "care_team_assignments"):
            db.execute(text(f"DELETE FROM {table}"))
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


def observations():
    with SessionLocal() as db:
        return {(o.user_id, o.patient_id): o.hits for o in db.query(CareTeamObservation)}


def opens(client, who):
    response = client.get(RECORD, headers=user(who))
    assert response.status_code == 200, response.text  # log mode never refuses
    return response


def assign(who, scope, target, **kw):
    with SessionLocal() as db:
        return care_team.assign(db, who, scope, target, granted_by="Ward sister", **kw).id


def test_off_by_default_nothing_is_evaluated(client):
    assert settings.care_team_mode == "off"
    opens(client, JUNIOR)
    assert observations() == {}


def test_log_mode_records_a_would_be_denial_without_refusing(client, monkeypatch, lines):
    mode(monkeypatch)
    for _ in range(3):
        opens(client, JUNIOR)
    assert observations() == {(JUNIOR, RAVI): 3}
    [event] = [e for e in lines() if e["event"] == security_events.CARE_TEAM_WOULD_DENY]  # first one only
    assert event["account"] == JUNIOR and event["outcome"] == "log_only"
    assert all(RAVI not in json.dumps(e) for e in lines())  # patient ids stay out of the logs


def test_admin_and_roles_outside_the_setting_are_not_evaluated(client, monkeypatch):
    mode(monkeypatch, care_team_roles=frozenset({"nurse"}))
    opens(client, ADMIN)
    opens(client, JUNIOR)
    assert observations() == {}
    opens(client, NURSE)
    assert set(observations()) == {(NURSE, RAVI)}


def test_patient_encounter_and_ward_assignments_count_while_active(client, monkeypatch):
    mode(monkeypatch)
    assign(JUNIOR, "patient", RAVI, kind="cross_cover", hours=12)
    assign(SENIOR, "encounter", "enc_ipd_1")
    assign(NURSE, "ward", "Ward 4B")
    for who in (JUNIOR, SENIOR, NURSE):
        opens(client, who)
    assert observations() == {}
    with SessionLocal() as db:
        assert care_team.access_reason(db, JUNIOR, RAVI) == "patient"
        assert care_team.access_reason(db, SENIOR, RAVI) == "encounter"
        assert care_team.access_reason(db, NURSE, RAVI) == "ward"


def test_ended_revoked_and_closed_stay_assignments_do_not_count(client, monkeypatch):
    mode(monkeypatch)
    ended = assign(JUNIOR, "patient", RAVI, hours=1)
    revoked = assign(SENIOR, "patient", RAVI)
    assign(NURSE, "ward", "ICU")  # Ravi's ICU stay is closed
    with SessionLocal() as db:
        row = db.get(CareTeamAssignment, ended)
        row.starts_at, row.ends_at = utcnow() - timedelta(hours=3), utcnow() - timedelta(hours=2)
        db.commit()
        assert care_team.revoke(db, revoked) and not care_team.revoke(db, revoked)
    for who in (JUNIOR, SENIOR, NURSE):
        opens(client, who)
    assert set(observations()) == {(JUNIOR, RAVI), (SENIOR, RAVI), (NURSE, RAVI)}


def test_break_glass_needs_a_reason_is_audited_alerted_and_time_limited(client, monkeypatch, lines):
    mode(monkeypatch, break_glass_minutes=30)
    url = f"/api/care-team/break-glass/{RAVI}"
    assert client.post(url, json={"reason": "short"}, headers=user(JUNIOR)).status_code == 400
    response = client.post(url, json={"reason": "Cardiac arrest call on Ward 4B"}, headers=user(JUNIOR))
    assert response.status_code == 200
    opens(client, JUNIOR)
    assert observations() == {}
    with SessionLocal() as db:
        row = db.query(BreakGlassAccess).one()
        assert row.expires_at - row.started_at == timedelta(minutes=30)
        audit = db.query(AuditEntry).filter(AuditEntry.action == "break_glass").one()
        assert audit.patient_id == RAVI and audit.meta["reason"] == "Cardiac arrest call on Ward 4B"
        row.started_at, row.expires_at = utcnow() - timedelta(hours=2), utcnow() - timedelta(hours=1)
        db.commit()
    [alert] = [e for e in lines() if e["event"] == "alert" and e["rule"] == "break_glass"]
    assert alert["account"] == JUNIOR and alert["minutes"] == 30 and RAVI not in json.dumps(alert)
    opens(client, JUNIOR)  # expired: a would-be denial again
    assert observations() == {(JUNIOR, RAVI): 1}


def test_break_glass_is_refused_when_off_for_non_clinical_roles_and_unknown_patients(client, monkeypatch):
    body = {"reason": "Emergency review needed"}
    assert client.post(f"/api/care-team/break-glass/{RAVI}", json=body, headers=user(JUNIOR)).status_code == 409
    mode(monkeypatch)
    assert client.post(f"/api/care-team/break-glass/{RAVI}", json=body, headers=user(ADMIN)).status_code == 403
    assert client.post("/api/care-team/break-glass/pat_nobody", json=body, headers=user(JUNIOR)).status_code == 403


def test_only_an_admin_reviews_would_be_denials(client, monkeypatch):
    mode(monkeypatch)
    opens(client, JUNIOR)
    assert client.get("/api/care-team/review", headers=user(SENIOR)).status_code == 403
    review = client.get("/api/care-team/review", headers=user(ADMIN)).json()
    assert review["mode"] == "log" and [(o["user_id"], o["patient_id"], o["hits"]) for o in review["observations"]] == [
        (JUNIOR, RAVI, 1)]


def test_a_failing_evaluation_never_changes_a_clinical_request(client, monkeypatch):
    mode(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(care_team, "access_reason", broken)
    opens(client, JUNIOR)


def test_there_is_no_enforcing_mode():
    config = dataclasses.replace(settings, care_team_mode="enforce")
    assert any("CARE_TEAM_MODE" in p for p in startup_problems(config, True))
    assert not any("CARE_TEAM" in p for p in startup_problems(dataclasses.replace(settings, care_team_mode="log"), True))
    assert any("CARE_TEAM_ROLES" in p for p in startup_problems(
        dataclasses.replace(settings, care_team_roles=frozenset({"surgeon"})), True))


def test_requests_that_name_no_patient_are_not_evaluated(client, monkeypatch):
    mode(monkeypatch)
    saved = client.headers.pop("X-Patient-Id", None)  # clinical mode's test client names Ravi (conftest, AZ-12)
    try:
        assert client.get("/api/recent-patients", headers=user(JUNIOR)).status_code == 200
    finally:
        if saved:
            client.headers["X-Patient-Id"] = saved
    assert observations() == {}
    assert client.get("/api/recent-patients", headers={**user(JUNIOR), "X-Patient-Id": RAVI}).status_code == 200
    assert observations() == {(JUNIOR, RAVI): 1}


def test_assignment_command_validates_and_records(capsys):
    assert care_team_cli.main(["assign", JUNIOR, "ward", "Ward 4B", "--granted-by", "Ward sister", "--hours", "8"]) == 0
    assert care_team_cli.main(["assign", "u_nobody", "ward", "Ward 4B", "--granted-by", "X"]) == 1
    assert care_team_cli.main(["assign", JUNIOR, "bed", "4", "--granted-by", "X"]) == 2
    assert care_team_cli.main(["revoke", "cta_missing"]) == 1
    with SessionLocal() as db:
        [row] = db.query(CareTeamAssignment).all()
        assert (row.scope, row.target, row.granted_by) == ("ward", "Ward 4B", "Ward sister")
        assert row.ends_at - row.starts_at == timedelta(hours=8)
        assert db.query(AuditEntry).filter(AuditEntry.action == "care_team_assigned").count() >= 1
