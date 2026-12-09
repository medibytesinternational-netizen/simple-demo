"""Main Prompt 3: SEC-19 seeding, SEC-15 ValueError text, SEC-14 report-only CSP, SUS-04 transcription
client hardening and SEC-17 container user."""

from __future__ import annotations

import base64
import hashlib
import logging
import textwrap
from pathlib import Path

import pytest

from app import main
from app.db import SessionLocal
from app.integrations import medibytes_transcription as transcription_client
from app.models import AuditEntry, Patient
from app.seed import audit_maintenance, ensure_seed

from .helpers import FakeMediBytesHTTP
from .test_sec01_auth import _probe

ROOT = Path(__file__).resolve().parents[2]


# ---------- SEC-19: startup never clears a database that holds patients ----------

def test_startup_keeps_a_database_that_has_patients_but_no_demo_patient(client):
    with SessionLocal() as db, audit_maintenance():
        db.query(Patient).filter(Patient.id == "pat_ravi").delete()
        db.add(Patient(id="pat_real", mrn="H-1", name="Real Patient", age=40, sex="Female"))
        db.commit()
        audits = db.query(AuditEntry).count()
        assert audits > 0
        ensure_seed(db)
        assert db.get(Patient, "pat_real") is not None
        assert db.get(Patient, "pat_ravi") is None  # not re-seeded over real data
        assert db.query(AuditEntry).count() == audits  # nothing cleared


PRODUCTION_STARTUP = textwrap.dedent("""
    from fastapi.testclient import TestClient
    from app.db import SessionLocal, init_db
    from app.models import Patient, UserAccount
    init_db()
    with SessionLocal() as db:
        db.add(Patient(id="pat_real", mrn="H-1", name="Real Patient", age=40, sex="Female"))
        db.commit()
    from app.main import app
    with TestClient(app):
        pass
    with TestClient(app):  # a second start (redeploy) changes nothing either
        pass
    with SessionLocal() as db:
        assert [p.id for p in db.query(Patient)] == ["pat_real"], [p.id for p in db.query(Patient)]
        assert db.query(UserAccount).count() == 0
    print("kept-ok")
""")


def test_production_startup_keeps_existing_data_and_adds_no_demo_accounts(tmp_path):
    result = _probe(tmp_path, {"MEDIBYTES_ENV": "production", "MEDIBYTES_DEMO": ""}, PRODUCTION_STARTUP)
    assert "kept-ok" in result.stdout, result.stderr[-2000:]


def test_production_starts_empty_with_no_demo_patient(tmp_path):
    code = textwrap.dedent("""
        from fastapi.testclient import TestClient
        from app.main import app
        from app.db import SessionLocal
        from app.models import Patient, UserAccount
        with TestClient(app) as c:
            assert c.get("/api/health").headers["strict-transport-security"] == "max-age=31536000"
        with SessionLocal() as db:
            assert db.query(Patient).count() == 0 and db.query(UserAccount).count() == 0
        print("empty-ok")
    """)
    result = _probe(tmp_path, {"MEDIBYTES_ENV": "production", "MEDIBYTES_DEMO": ""}, code)
    assert "empty-ok" in result.stdout, result.stderr[-2000:]


# ---------- SEC-11: purging a patient keeps their audit history ----------

def _audit_for(db, patient_id):
    return db.query(AuditEntry).filter(AuditEntry.patient_id == patient_id).count()


def test_patient_purge_keeps_the_audit_history(client):
    from app.seed import purge_patients_except

    pid = client.post("/api/patients", json={"name": "Lata Iyer", "age": 50, "sex": "Female",
                                             "no_known_allergies": True}).json()["patient"]["id"]
    with SessionLocal() as db:
        before = _audit_for(db, pid)
        assert before > 0
        assert purge_patients_except(db, {"pat_ravi"}) == [pid]
        assert db.get(Patient, pid) is None
        assert _audit_for(db, pid) == before


def test_startup_cohort_clean_up_keeps_the_audit_history(client):
    from app.services.timeline import add_audit

    with SessionLocal() as db:
        db.add(Patient(id="pat_anita", mrn="MB-2042", name="Anita Desai", age=67, sex="Female"))
        add_audit(db, "patient_registered", "patient", "pat_anita", "pat_anita")
        db.commit()
        ensure_seed(db)
        assert db.get(Patient, "pat_anita") is None
        assert _audit_for(db, "pat_anita") == 1


# ---------- SEC-15: ValueError text ----------

def test_an_app_raised_value_error_keeps_its_message(client):
    response = client.post("/api/credits/packs", json={"size": 7})
    assert response.status_code == 400 and response.json()["detail"].startswith("Packs are")


def test_a_library_value_error_is_logged_not_shown(client, monkeypatch, caplog):
    def broken(_db):
        int("C:\\internal\\medibytes.db")  # raised inside Python, not by the app

    monkeypatch.setattr("app.services.credits.status", broken)
    with caplog.at_level(logging.WARNING, logger="medibytes.errors"):
        response = client.get("/api/credits")
    assert response.status_code == 400
    assert response.json() == {"detail": "The request could not be processed."}
    assert "internal" in caplog.text


# ---------- SEC-14: report-only CSP ----------

def test_report_only_csp_hashes_the_served_inline_script(tmp_path):
    for newline in ("\n", "\r\n"):  # a Windows checkout and a Linux build must both match
        script = f"{newline}  document.documentElement.dataset.theme = 'light';{newline}"
        index = tmp_path / "index.html"
        index.write_bytes(f"<html><script>{script}</script></html>".encode())
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in main.report_only_csp(index)
    policy = main.report_only_csp(tmp_path / "missing.html")
    for part in ("default-src 'self'", "object-src 'none'", "frame-ancestors 'self'", "base-uri 'self'", "'unsafe-hashes'"):
        assert part in policy
    assert "'unsafe-inline'" not in policy.split("script-src", 1)[1].split(";", 1)[0]  # no inline scripts by default


@pytest.mark.parametrize("path", ["/api/health", "/api/meta", "/api/no-such-route"])
def test_report_only_csp_and_enforced_frame_ancestors_on_responses(client, path):
    response = client.get(path)
    assert response.headers["content-security-policy"] == "frame-ancestors 'self'"  # still enforced
    assert "default-src 'self'" in response.headers["content-security-policy-report-only"]
    assert "strict-transport-security" not in response.headers  # development may run on plain http; production test sends it


# ---------- SUS-04: transcription client ----------

def test_the_service_gets_a_neutral_file_name(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    client.post("/api/patients/pat_ravi/consents",
                json={"consent_type": "consultation_capture", "granted": True, "note": "test"})
    encounter = client.get("/api/meta").json()["encounter"]["id"]
    response = client.post(
        f"/api/notes/transcribe?encounter_id={encounter}",
        files={"file": ("Ravi Menon MB-1001 consult.WEBM", b"abc", "audio/webm")}, data={"feature": "F4"},
    )
    assert response.status_code == 200, response.text
    assert [name for name, _type, _audio in fake.calls] == ["recording.webm"]


def test_no_clear_text_transcription_calls_in_production(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    monkeypatch.setattr(transcription_client, "settings", SimpleNamespace(
        production=True, medibytes_base_url="http://transcription.example", medibytes_timeout_seconds=1))
    with pytest.raises(transcription_client.MediBytesRequestError) as refused:
        asyncio.run(transcription_client.get_job("job-1"))  # refused before any network call
    assert refused.value.status_code == 503


# ---------- SEC-17: container user ----------

def test_the_image_runs_as_an_unprivileged_user_with_one_writable_folder():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    final_stage = dockerfile.rsplit("FROM ", 1)[1]
    assert "USER medibytes" in final_stage and "--uid 10001" in final_stage
    assert final_stage.index("USER medibytes") < final_stage.index("CMD")
    assert "chown -R medibytes:medibytes /app/data" in final_stage and "chown -R medibytes /app/backend" not in final_stage
    assert "DATABASE_URL=sqlite:////app/data/medibytes.db" in final_stage and "UPLOADS_DIR=/app/data/uploads" in final_stage
    assert "backend/.env" in (ROOT / ".dockerignore").read_text(encoding="utf-8")
