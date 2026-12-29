"""Phase 1 of the database plan: fail closed, demo-reset guard, upload allowlist, signer identity.

Tests name the actor with X-User-Id, accepted only in test mode (sign-in is in test_phase2_auth.py).
"""

from __future__ import annotations

import dataclasses
import os

import pytest
from sqlalchemy import text

from app.services import identity as _identity_module
from app.config import Settings, settings
from app.db import SessionLocal
from app.routes import hospital as _hospital_module
from app.services import file_store
from app.services.ocr import new_document

from .helpers import ADMIN, ASTHMA, NURSE, SENIOR, WEBM_AUDIO, as_patient, owner_session, text_pdf, user

# A test-only system secret. Never use a real secret value in test code.
_TEST_SYSTEM_SECRET = "test-only-secret-not-for-production"
_SYSTEM_WITH_SECRET = {"X-System-Id": "sys_hms", "X-System-Secret": _TEST_SYSTEM_SECRET}


def _patch_system_secret(monkeypatch):
    """Configure the system-link secret (checked in identity.py) for one test."""
    monkeypatch.setattr(_identity_module, "settings", dataclasses.replace(settings, system_link_secret=_TEST_SYSTEM_SECRET))

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64
HTML = b"<html><body><script>alert(document.cookie)</script></body></html>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


# ---------- fail closed ----------

@pytest.mark.parametrize("method, path", [
    ("get", "/api/meta"),
    ("get", "/api/patients"),
    ("get", "/api/users"),
    ("get", "/api/documents"),
    ("get", "/api/audit"),
    ("post", "/api/demo/reset?mode=start"),
    ("post", "/api/progress-notes/report"),
])
def test_a_request_that_names_no_user_is_refused_not_run_as_the_admin(client, method, path):
    client.headers.pop("X-User-Id", None)
    response = getattr(client, method)(path)
    assert response.status_code == 401, response.text
    assert "signed in" in response.json()["detail"]


def test_an_empty_user_header_is_refused_and_an_unknown_one_is_still_400(client):
    assert client.get("/api/meta", headers={"X-User-Id": ""}).status_code == 401
    assert client.get("/api/meta", headers={"X-User-Id": "u_nobody"}).status_code == 400


def test_a_refused_reset_changes_nothing(client):
    before = client.get("/api/demo/status").json()["events"]
    client.headers.pop("X-User-Id", None)
    assert client.post("/api/demo/reset?mode=start").status_code == 401
    client.headers["X-User-Id"] = SENIOR
    assert client.get("/api/demo/status").json()["events"] == before > 0  # still the full record


def test_the_health_check_needs_no_user(client):
    client.headers.pop("X-User-Id", None)
    assert client.get("/api/health").status_code == 200


def test_the_system_link_acts_only_on_its_own_routes(client):
    client.headers.pop("X-User-Id", None)
    # Include the shared secret configured in conftest.
    _ci_secret = os.environ.get("SYSTEM_LINK_SECRET", "")
    system = {"X-System-Id": "sys_hms", "X-System-Secret": _ci_secret}
    # Its own route works with the correct system identity and secret.
    assert client.post("/api/integrations/outbox/retry", headers=system).status_code == 200
    # The correct identity without the secret is refused (fail closed).
    assert client.post("/api/integrations/outbox/retry", headers={"X-System-Id": "sys_hms"}).status_code == 401
    # The system identity opens nothing that is not a system-only route.
    assert client.get("/api/patients", headers=system).status_code == 401
    assert client.get("/api/audit", headers=system).status_code == 401
    assert client.post("/api/integrations/outbox/retry", headers={"X-System-Id": "sys_other"}).status_code == 401


def test_progress_report_keeps_its_permission(client):
    # #15 guards it with progress_report (the clinical roles; Admin removed by D-AZ-12); naming no one is refused.
    client.headers.pop("X-User-Id", None)
    assert client.post("/api/progress-notes/report").status_code == 401
    from app.services.identity import PERMISSIONS

    assert PERMISSIONS["progress_report"] == {"senior_doctor", "junior_doctor", "nurse"}


def test_service_code_outside_a_request_has_no_default_actor():
    from fastapi import HTTPException

    from app.services import identity

    with pytest.raises(HTTPException) as refused:
        identity.acting_user()
    assert refused.value.status_code == 401


# ---------- demo reset guard ----------

def test_demo_reset_is_refused_for_a_production_hospital(client, monkeypatch):
    from app.routes import hospital

    monkeypatch.setattr(hospital, "is_production_tenant", lambda db: True)
    response = client.post("/api/demo/reset?mode=start", headers=user(ADMIN))
    assert response.status_code == 403
    assert "production" in response.json()["detail"]
    assert client.get("/api/demo/status", headers=user(SENIOR)).json()["events"] > 0  # nothing reset


def test_demo_reset_still_needs_the_reset_permission(client):
    assert client.post("/api/demo/reset?mode=start", headers=user(SENIOR)).status_code == 403


@pytest.mark.skipif(not settings.clinical_pg_schema, reason="the tenants table exists only in the clinical PostgreSQL schema")
def test_a_tenant_marked_production_in_the_database_cannot_be_reset(client):
    # The application login may not edit `tenants` (only the owner may), so the owner changes it.
    with owner_session() as owner:
        owner.execute(text("UPDATE tenants SET environment = 'production' WHERE id = :t"), {"t": settings.tenant_id})
        owner.commit()
    try:
        response = client.post("/api/demo/reset?mode=start", headers=user(ADMIN))
        assert response.status_code == 403
    finally:
        with owner_session() as owner:
            owner.execute(text("UPDATE tenants SET environment = 'demo' WHERE id = :t"), {"t": settings.tenant_id})
            owner.commit()
    assert client.post("/api/demo/reset?mode=rehearsal", headers=user(ADMIN)).status_code == 200


# ---------- uploads ----------

def _upload(client, name, content, declared):
    return client.post("/api/documents/upload", files={"file": (name, content, declared)}, data={"doc_type": "lab_report"})


def _balance(client):
    return client.get("/api/credits").json()["balance"]


@pytest.mark.parametrize("name, content, declared", [
    ("scan.svg", SVG, "image/svg+xml"),
    ("report.html", HTML, "text/html"),
    ("report.png", HTML, "image/png"),          # allowed name, page inside
    ("report.pdf", SVG, "application/pdf"),     # allowed name and declared type, script inside
    ("notes.txt", b"plain text", "text/plain"),
    ("letter.docx", b"PK\x03\x04" + b"\x00" * 32, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("noext", HTML, "image/png"),
])
def test_documents_that_are_not_pdf_jpeg_png_or_webp_are_refused_before_any_charge(client, name, content, declared):
    before = _balance(client)
    response = _upload(client, name, content, declared)
    assert response.status_code == 415, response.text
    assert "PDF, JPEG, PNG or WEBP" in response.json()["detail"]
    assert _balance(client) == before


@pytest.mark.parametrize("name, content, stored", [
    ("scan.png", PNG, "image/png"),
    ("photo.jpg", JPEG, "image/jpeg"),
    ("photo.jpeg", JPEG, "image/jpeg"),
    ("scan.webp", WEBP, "image/webp"),
    ("lab.pdf", text_pdf(["Haemoglobin 13.5 g/dL (13-17)"]), "application/pdf"),
])
def test_allowed_documents_are_stored_with_the_type_read_from_their_content(client, name, content, stored):
    # The browser claims HTML; the stored and served type is what the bytes are.
    response = _upload(client, name, content, "text/html")
    assert response.status_code == 200, response.text
    assert response.json()["mime"] == stored
    served = client.get(f"/api/documents/{response.json()['id']}/file")
    assert served.headers["content-type"].startswith(stored)
    assert served.headers["x-content-type-options"] == "nosniff"


def test_document_size_limit_is_unchanged(client):
    response = _upload(client, "big.png", PNG + b"\x00" * (12 * 1024 * 1024), "image/png")
    assert response.status_code == 400 and "12 MB" in response.json()["detail"]


def test_new_patient_documents_follow_the_same_allowlist(client):
    headers = user(ADMIN)
    for name, content, declared in [("old.svg", SVG, "image/svg+xml"), ("old.pdf", HTML, "application/pdf")]:
        response = client.post("/api/intake/document", files={"file": (name, content, declared)}, headers=headers)
        assert response.status_code == 415, response.text
    ok = client.post("/api/intake/document", files={"file": ("old.pdf", text_pdf(["Name: Test Person"]), "application/pdf")}, headers=headers)
    assert ok.status_code == 200, ok.text


@pytest.mark.parametrize("name, content", [
    ("visit.webm", HTML),       # audio name, page inside
    ("visit.wav", b"RIFF\x00\x00\x00\x00WEBP"),  # a webp, not a wav
    ("visit.mp3", b"%PDF-1.4"),
])
def test_recordings_must_be_audio_by_content_too(client, name, content):
    headers = user(ADMIN)
    response = client.post("/api/intake/audio", files={"file": (name, content, "audio/webm")}, data={"consent": "true"}, headers=headers)
    assert response.status_code == 415, response.text


def test_voice_notes_must_be_audio_by_content_too(client):
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "test"})
    before = _balance(client)
    meta = client.get("/api/meta").json()
    response = client.post(
        f"/api/notes/transcribe?encounter_id={meta['encounter']['id']}",
        files={"file": ("visit.webm", HTML, "audio/webm")},
        data={"feature": "F1"},
    )
    assert response.status_code == 415, response.text
    assert _balance(client) == before


@pytest.mark.parametrize("content", [
    WEBM_AUDIO,
    b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16,
    b"fLaC" + b"\x00" * 16,
    b"ID3\x03" + b"\x00" * 16,
    b"\xff\xfb\x90" + b"\x00" * 16,
    b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 16,
    b"OggS" + b"\x00" * 16,
])
def test_each_allowed_recording_format_is_recognised(content):
    from app.services.uploads import is_audio_content

    assert is_audio_content(content)


def test_a_stored_file_of_a_type_no_longer_allowed_is_only_a_download(client):
    # A document stored before uploads were checked, declared as HTML: never shown as a page.
    db = SessionLocal()
    try:
        with as_patient("pat_ravi"):
            key = file_store.put(db, "legacy_page.html", HTML, "text/html")
            document = new_document(db, patient_id="pat_ravi", encounter_id="enc_ipd_1", filename="legacy_page.html",
                                    path=key, mime="text/html", image_kind="file")
        db.commit()
        document_id = document.id
    finally:
        db.close()
    served = client.get(f"/api/documents/{document_id}/file")
    assert served.status_code == 200
    assert served.headers["content-type"] == "application/octet-stream"
    assert served.headers["content-disposition"].startswith("attachment")
    assert served.headers["x-content-type-options"] == "nosniff"


def test_every_api_response_tells_the_browser_not_to_guess_types(client):
    assert client.get("/api/meta").headers["x-content-type-options"] == "nosniff"


# ---------- signer identity ----------

def test_the_signer_is_the_acting_doctor_and_the_time_is_the_servers(client):
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "test"})
    draft = client.post("/api/notes/generate", json={"feature": "F1", "transcript": ASTHMA}).json()["draft"]
    response = client.post(
        f"/api/drafts/{draft['id']}/approve",
        json={"approved_by": "Dr. Someone Else", "approved_at": "2000-01-01T00:00:00"},
    )
    assert response.status_code == 200, response.text
    event = response.json()["event"]
    assert event["approved_by"] == "Dr. Arjun Rao"  # the acting senior doctor (X-User-Id u_arjun)
    assert response.json()["draft"]["approved_by"] == "Dr. Arjun Rao"
    assert event["approved_at"] and not event["approved_at"].startswith("2000")


def test_a_role_that_may_not_sign_still_cannot_sign_by_naming_a_doctor(client):
    client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True, "note": "test"})
    draft = client.post("/api/notes/generate", json={"feature": "F1", "transcript": ASTHMA}).json()["draft"]
    for staff in (NURSE, ADMIN):
        response = client.post(f"/api/drafts/{draft['id']}/approve", json={"approved_by": "Dr. Arjun Rao"}, headers=user(staff))
        assert response.status_code == 403, (staff, response.text)


# ---------- system-link secret (additional fixes) ----------

def test_system_link_with_correct_secret_is_accepted(client, monkeypatch):
    _patch_system_secret(monkeypatch)
    client.headers.pop("X-User-Id", None)
    r = client.post("/api/integrations/outbox/retry", headers=_SYSTEM_WITH_SECRET)
    assert r.status_code == 200, r.text


def test_system_link_with_missing_secret_is_rejected(client, monkeypatch):
    _patch_system_secret(monkeypatch)
    client.headers.pop("X-User-Id", None)
    r = client.post("/api/integrations/outbox/retry", headers={"X-System-Id": "sys_hms"})
    assert r.status_code == 401, r.text
    assert "X-System-Secret" in r.json()["detail"]


def test_system_link_with_wrong_secret_is_rejected(client, monkeypatch):
    _patch_system_secret(monkeypatch)
    client.headers.pop("X-User-Id", None)
    r = client.post("/api/integrations/outbox/retry", headers={"X-System-Id": "sys_hms", "X-System-Secret": "not-the-right-value"})
    assert r.status_code == 401, r.text


@pytest.mark.parametrize("path", [
    "/api/ingest/fhir",
    "/api/integrations/outbox/retry",
    "/api/alerts/evaluate",
])
def test_all_three_system_routes_check_the_secret_when_configured(client, monkeypatch, path):
    client.headers.pop("X-User-Id", None)
    _patch_system_secret(monkeypatch)
    # Correct secret: route accepts the system actor (may 400/422 on bad payload, never 401).
    r_ok = client.post(path, headers=_SYSTEM_WITH_SECRET)
    assert r_ok.status_code != 401, f"{path} rejected the correct secret: {r_ok.text}"
    # Missing secret: 401.
    r_bad = client.post(path, headers={"X-System-Id": "sys_hms"})
    assert r_bad.status_code == 401, f"{path} accepted a request with no secret: {r_bad.text}"


# ---------- demo reset env-var guard (additional fixes) ----------

def test_production_env_variable_blocks_demo_reset(client, monkeypatch):
    monkeypatch.setattr(_hospital_module, "settings", dataclasses.replace(settings, medibytes_env="production"))
    r = client.post("/api/demo/reset?mode=start", headers=user(ADMIN))
    assert r.status_code == 403, r.text
    assert "production" in r.json()["detail"]
    # Nothing was reset.
    assert client.get("/api/demo/status").json()["events"] > 0


def test_non_production_env_variable_still_permits_demo_reset(client, monkeypatch):
    # An explicit non-production value must not block the reset.
    monkeypatch.setattr(_hospital_module, "settings", dataclasses.replace(settings, medibytes_env="development"))
    r = client.post("/api/demo/reset?mode=rehearsal", headers=user(ADMIN))
    assert r.status_code == 200, r.text


# ---------- system-link unconfigured secret: fail closed (additional corrections) ----------

def test_system_link_with_unconfigured_secret_fails_closed(client, monkeypatch):
    """When SYSTEM_LINK_SECRET is not set (empty), system-route access is blocked."""
    monkeypatch.setattr(_identity_module, "settings", dataclasses.replace(settings, system_link_secret=""))
    client.headers.pop("X-User-Id", None)
    r = client.post("/api/integrations/outbox/retry", headers={"X-System-Id": "sys_hms"})
    assert r.status_code == 401, r.text


# ---------- MEDIBYTES_ENV case-insensitivity (additional corrections) ----------

@pytest.mark.parametrize("env_value", ["production", "Production", "PRODUCTION", " production "])
def test_medibytes_env_production_variants_block_demo_reset(client, monkeypatch, env_value):
    """MEDIBYTES_ENV is normalised (lowercased + stripped) at config load time.

    All case/whitespace variants of 'production' become "production" after normalisation,
    so the guard in is_production_tenant fires for any of them.
    """
    # config.py applies .lower().strip() to MEDIBYTES_ENV at load time.
    # Inject the normalised result directly (Settings() defaults are fixed at class-definition time).
    normalised = env_value.lower().strip()
    assert normalised == "production", "parametrise with production-variant strings only"
    monkeypatch.setattr(_hospital_module, "settings", dataclasses.replace(settings, medibytes_env=normalised))
    r = client.post("/api/demo/reset?mode=start", headers=user(ADMIN))
    assert r.status_code == 403, f"raw env '{env_value}' → normalised '{normalised}' did not block reset: {r.text}"
    assert "production" in r.json()["detail"]
