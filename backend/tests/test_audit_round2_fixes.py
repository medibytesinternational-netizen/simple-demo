"""Second round of fixes from the code audit of f09b6c9 (numbers are the audit's findings):

2  credits are checked before an outside AI call and charged after it, so the balance row is never locked during it
4  a person's id and email share one sign-in budget
6  the scan and intake readers use the configured AI provider
7  committing a document takes its row lock before the "already confirmed" check
8  production start-up refuses an app login that lacks rights on a tenant table (PostgreSQL)
9  the hospital-wide prefetch loads only each patient's latest stay, and any other stay is read as usual
10 the transcription and intake-audio routes do their database and storage work off the event loop
11 removing a passkey takes the account's row lock before counting what is left
12 a half-finished sign-in ends when the password changes
14 an unset MEDIBYTES_ENV on a hosting platform is refused
15 unreadable model confidence becomes 0 (a person checks the value) instead of crashing the upload
16 database errors are logged without the query's values
17 a repeated dose request is recorded once; an alert can be acknowledged or dismissed only while open
18 sign-in counters quiet for a day can be purged by the operator
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import secrets
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.config import settings, startup_problems
from app.db import SessionLocal, engine
from app.models import Encounter, LoginThrottle, SecurityAlertCounter, StaffUser, TimelineEvent
from app.services import auth, intake, llm, login_limits, ocr, security_alerts, timeline

from .helpers import ADMIN, NURSE, SENIOR, WEBM_AUDIO, FakeMediBytesHTTP, text_pdf, user
from .test_f06_medicines import give, start_paracetamol
from .test_phase2_mfa_and_accounts import (CSRF, NEW_PASSWORD, PASSWORD, _fresh, browser, enrol, mfa_on,  # noqa: F401
                                           reauth, sign_in, signed_in, use_settings)

from app.routes.auth import SIGN_IN_AGAIN  # noqa: E402

DOCTOR = user(SENIOR)
WRONG = "wrong-password-123"


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


# ---------- 2. credits: checked before, charged after the outside call ----------

@pytest.fixture()
def order_of_calls(monkeypatch):
    """Records "ai" when the outside call runs and "charge" when credits are charged, in order."""
    seen: list[str] = []
    from app.services import credits

    real_charge = credits.charge

    def charge(*args, **kwargs):
        seen.append("charge")
        return real_charge(*args, **kwargs)

    monkeypatch.setattr(credits, "charge", charge)
    return seen


def test_a_scan_upload_charges_after_reading_it(client, order_of_calls, monkeypatch):
    from app.routes import documents

    real = documents.run_ocr
    monkeypatch.setattr(documents, "run_ocr", lambda *a, **k: order_of_calls.append("ai") or real(*a, **k))
    pdf = text_pdf(["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40", "Creatinine 1.0 mg/dL (0.7-1.3)"])
    response = client.post("/api/documents/upload", files={"file": ("lab.pdf", pdf, "application/pdf")},
                           data={"doc_type": "lab_report"}, headers=DOCTOR)
    assert response.status_code == 200, response.text
    assert order_of_calls == ["ai", "charge"]


def test_an_intake_document_charges_after_reading_it(client, order_of_calls, monkeypatch):
    real = intake.extract
    monkeypatch.setattr(intake, "extract", lambda *a, **k: order_of_calls.append("ai") or real(*a, **k))
    pdf = text_pdf(["Rx", "Name: Arjun Menon", "Age: 45 years", "Tab Paracetamol 500 mg twice daily"])
    response = client.post("/api/intake/document", files={"file": ("rx.pdf", pdf, "application/pdf")}, headers=user(ADMIN))
    assert response.status_code == 200, response.text
    assert order_of_calls == ["ai", "charge"]


def test_a_reconciliation_charges_after_the_draft(client, order_of_calls, monkeypatch):
    from app.routes import medications

    real = medications.generate_draft
    monkeypatch.setattr(medications, "generate_draft", lambda *a, **k: order_of_calls.append("ai") or real(*a, **k))
    response = client.post("/api/medications/reconciliation/generate", headers=DOCTOR)
    assert response.status_code == 200, response.text
    assert order_of_calls == ["ai", "charge"]


def test_no_outside_call_is_made_when_the_pack_cannot_cover_it(client, monkeypatch):
    from app.routes import documents
    from app.services import credits

    def refuse(*_a, **_k):
        raise credits.CreditsExhausted("no credits left")

    called: list[str] = []
    monkeypatch.setattr(credits, "ensure_enough", refuse)
    monkeypatch.setattr(documents, "run_ocr", lambda *a, **k: called.append("ai"))
    pdf = text_pdf(["CITY LAB REPORT", "Creatinine 1.0 mg/dL (0.7-1.3)"])
    response = client.post("/api/documents/upload", files={"file": ("lab.pdf", pdf, "application/pdf")},
                           data={"doc_type": "lab_report"}, headers=DOCTOR)
    assert response.status_code == 402 and called == []


# ---------- 6 and 15. the configured provider, and model confidence that cannot crash ----------

class _FakeClient:
    def __init__(self, content: dict):
        reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(content)))])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_k: reply))


def test_the_scan_reader_uses_the_configured_client_and_cleans_confidence(monkeypatch):
    fields = [{"name": "Hb", "value": "9", "confidence": None}, {"name": "Na", "value": "140", "confidence": "high"},
              {"name": "K", "value": "4", "confidence": 1.5}, {"name": "Cl", "value": "100", "confidence": 0.7}, "junk"]
    monkeypatch.setattr(llm, "_client", lambda: _FakeClient({"fields": fields}))
    document = SimpleNamespace(doc_type="lab_report", mime="image/png", id="doc_x")
    data = ocr._live_extract(document, b"\x89PNG", True)
    assert [field["confidence"] for field in data["fields"]] == [0.0, 0.0, 1.0, 0.7]


def test_the_intake_reader_uses_the_configured_client(monkeypatch):
    used: list[str] = []

    def client():
        used.append("configured")
        raise RuntimeError("stop here")

    monkeypatch.setattr(llm, "_client", client)
    with pytest.raises(RuntimeError, match="stop here"):
        intake._live("Name: Arjun Menon", None, "document")
    assert used == ["configured"]


# ---------- 7. document commit takes the row lock first ----------

def test_committing_a_document_locks_it_before_the_check(client, monkeypatch):
    from app.routes import documents

    order: list[str] = []
    monkeypatch.setattr(documents, "lock_row", lambda db, row: order.append(f"lock:{row.ocr_status}"))
    doc = SimpleNamespace(ocr_status="confirmed", extracted={}, id="doc_x")
    with pytest.raises(Exception) as refused:
        documents._commit_document(None, doc, "Dr Test")
    assert order == ["lock:confirmed"] and getattr(refused.value, "status_code", None) == 409


# ---------- 9. the prefetch: latest stays only, others read as usual ----------

def test_the_prefetch_skips_older_stays_but_they_still_read_correctly(client):
    with SessionLocal() as db:
        active = db.query(Encounter).filter(Encounter.patient_id == "pat_ravi", Encounter.status == "active").first()
        old = Encounter(id="enc_old_test", patient_id="pat_ravi", status="discharged",
                        admitted_at=datetime(2020, 1, 1), discharged_at=datetime(2020, 1, 5))
        db.add(old)
        db.flush()
        timeline.add_event(db, patient_id="pat_ravi", encounter_id=old.id, type="note", title="old stay note",
                           occurred_at=datetime(2020, 1, 2), source="test", author_type="human", author_name="Test")
        db.commit()
    try:
        with SessionLocal() as db, timeline.prefetched(db):
            cache = db.info["prefetch"]
            assert ("pat_ravi", active.id) in cache["loaded"] and ("pat_ravi", "enc_old_test") not in cache["loaded"]
            assert all(key[1] != "enc_old_test" for key in cache["events"])
            assert [e.title for e in timeline.list_events(db, "pat_ravi", "enc_old_test")] == ["old stay note"]
    finally:
        with SessionLocal() as db:
            db.query(TimelineEvent).filter(TimelineEvent.encounter_id == "enc_old_test").delete()
            db.query(Encounter).filter(Encounter.id == "enc_old_test").delete()
            db.commit()


def test_the_prefetch_keeps_only_the_newest_device_readings(client, monkeypatch):
    monkeypatch.setattr(timeline, "PREFETCH_READINGS", 3)
    with SessionLocal() as db:
        active = db.query(Encounter).filter(Encounter.patient_id == "pat_ravi", Encounter.status == "active").first()
        base = datetime(2026, 10, 20, 8, 0)
        for minute in range(6):
            timeline.add_event(db, patient_id="pat_ravi", encounter_id=active.id, type="device_reading",
                               title=f"reading {minute}", occurred_at=base + timedelta(minutes=minute), source="test",
                               author_type="device", author_name="Monitor", payload={"test_reading": True})
        db.commit()
        try:
            every = db.query(TimelineEvent).filter(TimelineEvent.encounter_id == active.id,
                                                   TimelineEvent.type == "device_reading").all()
            newest_three = {e.id for e in sorted(every, key=lambda e: e.occurred_at, reverse=True)[:3]}
            with timeline.prefetched(db):
                kept = {e.id for e in db.info["prefetch"]["events"][("pat_ravi", active.id)] if e.type == "device_reading"}
            assert len(every) >= 6 and kept == newest_three
        finally:
            db.query(TimelineEvent).filter(TimelineEvent.encounter_id == active.id, TimelineEvent.type == "device_reading",
                                           TimelineEvent.source == "test").delete()
            db.commit()


# ---------- 10. voice routes run off the event loop ----------

def test_intake_audio_stores_the_recording_off_the_event_loop(client, monkeypatch):
    FakeMediBytesHTTP().install(monkeypatch)
    seen: list[bool] = []
    real = intake.create
    monkeypatch.setattr(intake, "create", lambda *a, **k: seen.append(_on_event_loop()) or real(*a, **k))
    response = client.post("/api/intake/audio", files={"file": ("visit.webm", WEBM_AUDIO, "audio/webm")},
                           data={"consent": "true"}, headers=user(ADMIN))
    assert response.status_code == 200, response.text
    assert seen == [False]


def test_a_voice_note_is_charged_off_the_event_loop(client, monkeypatch):
    from app.services import transcription

    FakeMediBytesHTTP().install(monkeypatch)
    seen: list[bool] = []
    real = transcription.charge_once
    monkeypatch.setattr(transcription, "charge_once", lambda *a, **k: seen.append(_on_event_loop()) or real(*a, **k))
    encounter_id = client.get("/api/meta", headers=DOCTOR).json()["encounter"]["id"]
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "t"},
                headers=DOCTOR)
    response = client.post(f"/api/notes/transcribe?encounter_id={encounter_id}",
                           files={"file": ("visit.webm", WEBM_AUDIO, "audio/webm")}, data={"feature": "F1"}, headers=DOCTOR)
    assert response.status_code == 200, response.text
    assert seen == [False]


# ---------- 4. id and email share one budget ----------

def test_failures_by_id_and_by_email_count_together(browser):
    with SessionLocal() as db:
        db.get(StaffUser, NURSE).email = "nurse.budget@example.invalid"
        db.commit()
    try:
        page = browser()
        for i in range(settings.login_max_failures_per_account):
            name = NURSE if i % 2 else "Nurse.Budget@example.invalid"
            assert sign_in(page, name, WRONG).status_code == 401
        assert sign_in(page, NURSE).status_code == 429
        assert sign_in(page, "nurse.budget@example.invalid").status_code == 429
    finally:
        with SessionLocal() as db:
            db.get(StaffUser, NURSE).email = None
            db.commit()


def test_no_request_connection_is_held_while_counting(browser, mfa_on, monkeypatch):
    """The counter opens its own connection; a request that still held one could drain the pool when many arrive at
    once (CI: 20 parallel sign-ins from one trusted browser timed out on a pool of 15)."""
    if not hasattr(engine.pool, "checkedout"):
        pytest.skip("this pool does not report checked-out connections")
    held: list[int] = []
    # The pool count is process-wide: the suspicious-login detector's own background thread (security_alerts) takes a
    # connection for each failed sign-in or code, and could be caught mid-count. Its rules are off here so only a
    # request's connection can show up; the detector is tested in test_phase4_security_alerts.py.
    monkeypatch.setattr(security_alerts, "settings", dataclasses.replace(
        security_alerts.settings, alert_account_failures=0, alert_spray_names=0, alert_mfa_failures=0))
    real = login_limits._count
    monkeypatch.setattr(login_limits, "_count", lambda attempt: held.append(engine.pool.checkedout()) or real(attempt))
    _, codes = enrol(signed_in(browser, SENIOR))
    page = browser()
    security_alerts.flush()
    held.clear()
    assert sign_in(page, SENIOR, WRONG).status_code == 401  # login
    assert sign_in(page, SENIOR).json()["mfa"] == "verify"
    assert page.post("/api/auth/login/mfa", json={"code": "000000"}, headers=CSRF).status_code in (400, 401)  # code step
    assert browser().post("/api/auth/reset", json={"username": SENIOR, "code": "x" * 12, "new_password": NEW_PASSWORD},
                          headers=CSRF).status_code == 400  # reset code
    assert len(held) >= 4 and set(held) == {0}, held


def test_an_unknown_name_is_still_counted_by_what_was_typed(client):
    with SessionLocal() as db:
        assert auth.throttle_key(db, "  U_Nobody  ") == "u_nobody"
        assert auth.throttle_key(db, NURSE.upper()) == NURSE


# ---------- 11. passkey removal locks the account first ----------

def test_a_removal_that_raced_another_is_counted_again_under_the_lock(browser, monkeypatch):
    """Two passkeys, no authenticator: the first count sees two, but by the time the lock is held the other request
    removed one. The re-count under the lock refuses, instead of removing the last factor without confirmation."""
    from app.services import passkeys

    order: list[str] = []
    counts = iter([[SimpleNamespace(id="pk1"), SimpleNamespace(id="pk2")], [SimpleNamespace(id="pk1")]])
    monkeypatch.setattr(auth, "lock_account", lambda db, user_id: order.append("lock"))
    monkeypatch.setattr(passkeys, "registered", lambda db, user_id: order.append("count") or next(counts))
    monkeypatch.setattr(passkeys, "remove_own", lambda *a, **k: order.append("removed") or True)
    page = signed_in(browser, SENIOR)
    assert reauth(page).status_code == 200
    response = page.post("/api/auth/passkeys/remove", json={"id": "pk1"}, headers=CSRF)
    assert response.status_code == 409 and order == ["count", "lock", "count"]


# ---------- 12. a password change ends a half-finished sign-in ----------

# A backup code, not the authenticator: enrolment just used the current step, which replay protection refuses.

def test_a_half_finished_sign_in_ends_when_the_password_changes(browser, mfa_on):
    _, codes = enrol(signed_in(browser, SENIOR))
    page = browser()
    assert sign_in(page, SENIOR).json()["mfa"] == "verify"
    with SessionLocal() as db:
        auth.set_password(db, SENIOR, NEW_PASSWORD)
    refused = page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF)
    assert refused.status_code == 401 and refused.json()["detail"] == SIGN_IN_AGAIN


def test_a_half_finished_sign_in_still_finishes_when_nothing_changed(browser, mfa_on):
    _, codes = enrol(signed_in(browser, SENIOR))
    page = browser()
    assert sign_in(page, SENIOR).json()["mfa"] == "verify"
    assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200


# ---------- 14. hosting platform with MEDIBYTES_ENV unset ----------

def test_an_unset_environment_on_a_hosting_platform_is_refused(monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    unset = startup_problems(dataclasses.replace(settings, medibytes_env="", database_url="sqlite:///./x.db"), under_pytest=True)
    assert any("hosting platform (RAILWAY_ENVIRONMENT" in problem for problem in unset)
    named = startup_problems(dataclasses.replace(settings, medibytes_env="development", database_url="sqlite:///./x.db"),
                             under_pytest=True)
    assert not any("hosting platform" in problem for problem in named)


# ---------- 16. no query values in logged database errors ----------

def test_database_errors_hide_the_query_values():
    assert engine.hide_parameters is True


# ---------- 17. doses and alerts ----------

def test_a_repeated_dose_request_is_recorded_once(fresh):
    order_id = start_paracetamol(fresh)
    first = give(fresh, order_id, request_id="form-1")
    again = give(fresh, order_id, request_id="form-1")
    other = give(fresh, order_id, request_id="form-2")
    assert first.status_code == again.status_code == other.status_code == 200
    assert first.json()["event"]["id"] == again.json()["event"]["id"] != other.json()["event"]["id"]
    listed = fresh.get("/api/medications/administrations").json()["administrations"]
    assert len(listed) == 2


def test_an_alert_is_closed_once(client):
    alerts = [a for a in client.get("/api/alerts", headers=DOCTOR).json()["alerts"] if a["status"] == "open"]
    assert len(alerts) >= 2, "the rehearsal data should have open alerts"
    first, second = alerts[0]["id"], alerts[1]["id"]
    assert client.post(f"/api/alerts/{first}/acknowledge", headers=DOCTOR).status_code == 200
    assert client.post(f"/api/alerts/{first}/acknowledge", headers=DOCTOR).status_code == 409
    dismissed = client.post(f"/api/alerts/{second}/dismiss", json={"reason": "Reviewed: expected", "category": "acted_on"},
                            headers=DOCTOR)
    assert dismissed.status_code == 200, dismissed.text
    assert client.post(f"/api/alerts/{second}/acknowledge", headers=DOCTOR).status_code == 409


# ---------- 18. stale counters can be purged ----------

def test_counters_quiet_for_a_day_are_purged_and_recent_ones_kept(client, monkeypatch):
    now = 10_000_000.0
    monkeypatch.setattr(login_limits, "_now", lambda: now)
    monkeypatch.setattr(security_alerts, "_now", lambda: now)
    login_limits.reset()
    old, recent = now - login_limits.STALE_SECONDS - 1, now - 60
    with SessionLocal() as db:
        db.query(SecurityAlertCounter).delete()
        db.add_all([
            LoginThrottle(kind="account", key_hash=b"o" * 32, failures=3, last_failure=old, locked_until=old),
            LoginThrottle(kind="account", key_hash=b"r" * 32, failures=3, last_failure=recent, locked_until=0.0),
            LoginThrottle(kind="account", key_hash=b"l" * 32, failures=9, last_failure=old, locked_until=now + 60),
            SecurityAlertCounter(rule="sign_in_failed", subject="old", last_at=old, last_alert_at=0.0),
            SecurityAlertCounter(rule="sign_in_failed", subject="recent", last_at=recent, last_alert_at=0.0),
        ])
        db.commit()
        assert login_limits.delete_stale(db) == 1 and security_alerts.delete_stale(db) == 1
        db.commit()
        assert {row.key_hash[:1] for row in db.query(LoginThrottle)} == {b"r", b"l"}
        assert [row.subject for row in db.query(SecurityAlertCounter)] == ["recent"]
        db.query(SecurityAlertCounter).delete()
        db.commit()
    login_limits.reset()


# ---------- 8. production refuses a login that lacks rights on a tenant table (PostgreSQL) ----------

LIVE = settings.database_url.startswith("postgresql") and settings.clinical_pg_schema


@pytest.mark.skipif(not LIVE, reason="needs the clinical PostgreSQL schema")
def test_a_tenant_table_the_login_cannot_use_is_reported():
    from app.db_roles import grant_problems, provision_app_role

    admin = create_engine(settings.migration_database_url or settings.database_url, poolclass=NullPool)
    with admin.connect() as conn:
        if not conn.execute(text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")).scalar_one():
            pytest.skip("needs an owner login that can create roles")
    role, password = "mb_grant_check", secrets.token_urlsafe(18)
    login = create_engine(make_url(settings.migration_database_url or settings.database_url).set(username=role, password=password),
                          poolclass=NullPool)
    try:
        with admin.begin() as conn:
            provision_app_role(conn, role, password)
        with login.connect() as conn:
            assert grant_problems(conn) == []
        with admin.begin() as conn:
            conn.execute(text("CREATE TABLE grant_check_tmp (tenant_id varchar(32), id text)"))
        with login.connect() as conn:
            problems = grant_problems(conn)
        assert len(problems) == 1 and "grant_check_tmp" in problems[0] and "SELECT, INSERT, UPDATE" in problems[0]
    finally:
        login.dispose()
        with admin.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS grant_check_tmp"))
            conn.execute(text(f"DROP OWNED BY {role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()
