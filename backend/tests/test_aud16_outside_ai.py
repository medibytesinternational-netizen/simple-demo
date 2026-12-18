"""AUD-16: outside AI services (OpenAI, Hugging Face, MediBytes transcription) are off in production until the
deployment says an agreement exists, and every call that is made leaves an audit entry without the content."""

from __future__ import annotations

import dataclasses
import json

import pytest
from sqlalchemy import select

from app.config import Settings, startup_problems
from app.config import settings as live_settings
from app.db import SessionLocal
from app.models import AuditEntry

from .helpers import ADMIN, SENIOR, FakeMediBytesHTTP, text_pdf, user
from .test_voice_upload import _consent, _post

SECRET_TEXT = "Patient reports crushing chest pain since morning and takes warfarin"
KEYS = dict(openai_api_key="sk-test", hf_token="", llm_mode="auto", llm_provider="openai", medibytes_api_key="mb-test")


def _config(**changes) -> Settings:
    base = dict(medibytes_env="production", outside_ai_approved=False, **KEYS)
    return dataclasses.replace(Settings(), **{**base, **changes})


# ---- the gate ----------------------------------------------------------------------------------
def test_production_without_approval_never_goes_live():
    config = _config()
    assert config.outside_ai_allowed is False
    assert config.live_llm is False and config.effective_llm_mode == "cached"


def test_production_with_approval_goes_live():
    config = _config(outside_ai_approved=True)
    assert config.outside_ai_allowed is True and config.effective_llm_mode == "live"


@pytest.mark.parametrize("env", ["", "development", "test"])
def test_other_environments_are_unchanged(env):
    config = _config(medibytes_env=env)
    assert config.outside_ai_allowed is True and config.effective_llm_mode == "live"


def test_the_approval_does_not_switch_on_a_service_that_has_no_key():
    assert _config(outside_ai_approved=True, openai_api_key="").effective_llm_mode == "cached"


def test_startup_does_not_refuse_but_says_what_is_off():
    config = _config()
    assert not [p for p in startup_problems(config, under_pytest=False) if "OUTSIDE_AI" in p]
    notice = config.outside_ai_notice()
    assert "OUTSIDE_AI_APPROVED=1" in notice and "sk-test" not in notice and "mb-test" not in notice
    assert _config(outside_ai_approved=True).outside_ai_notice() == ""
    assert _config(openai_api_key="", hf_token="", medibytes_api_key="").outside_ai_notice() == ""  # nothing configured, nothing to say
    assert _config(medibytes_env="").outside_ai_notice() == ""


# ---- production without approval sends nothing -------------------------------------------------
@pytest.fixture()
def unapproved(monkeypatch):
    monkeypatch.setattr(type(live_settings), "outside_ai_allowed", property(lambda _self: False))


@pytest.fixture()
def live(monkeypatch):
    """Live mode with the model calls replaced by recorders that fail, so the app falls back to its own readers."""
    monkeypatch.setattr(type(live_settings), "effective_llm_mode", property(lambda _self: "live"))
    calls: dict[str, int] = {"llm": 0, "ocr": 0, "intake": 0}

    def record(name):
        def fake(*_a, **_k):
            calls[name] += 1
            raise RuntimeError("model unavailable")

        return fake

    monkeypatch.setattr("app.services.llm._live_call", record("llm"))
    monkeypatch.setattr("app.services.ocr._live_extract", record("ocr"))
    monkeypatch.setattr("app.services.intake._live", record("intake"))
    return calls


def _outside_entries() -> list[AuditEntry]:
    db = SessionLocal()
    try:
        rows = list(db.scalars(select(AuditEntry).where(AuditEntry.action == "outside_ai_call").order_by(AuditEntry.created_at)))
        db.expunge_all()
        return rows
    finally:
        db.close()


@pytest.fixture()
def medibytes(monkeypatch):
    return FakeMediBytesHTTP().install(monkeypatch)


def test_unapproved_production_sends_no_audio(fresh, unapproved, medibytes):
    _consent(fresh)
    response = _post(fresh)
    assert response.status_code == 503
    assert "not approved" in response.json()["detail"].lower()
    assert medibytes.calls == []
    assert _outside_entries() == []


def test_unapproved_production_reads_documents_with_its_own_reader(client, unapproved):
    body = client.post("/api/documents/upload", files={"file": ("lab.pdf", text_pdf(["Creatinine 1.0 mg/dL (0.7-1.3)"]), "application/pdf")}).json()
    assert [f["name"] for f in body["extracted"]["fields"]] == ["Creatinine"]
    assert _outside_entries() == []


# ---- every call that is made is recorded, without its content ----------------------------------
def test_a_note_draft_call_is_recorded(client, live):
    response = client.post("/api/notes/generate", json={"feature": "F1", "transcript": SECRET_TEXT})
    assert response.status_code == 200, response.text
    assert live["llm"] >= 1
    (entry,) = [e for e in _outside_entries() if (e.after or {}).get("purpose", "").startswith("note_draft")]
    after = entry.after
    assert after["service"] in ("openai", "huggingface") and after["feature"] == "F1"
    assert after["patient_id"] == "pat_ravi" or entry.patient_id == "pat_ravi"
    assert after["outcome"] == "fell_back_to_cached" and after["characters"] > 0
    assert "crushing" not in json.dumps([entry.after, entry.meta, entry.before]) and "warfarin" not in json.dumps(entry.after)


def test_a_document_read_is_recorded(client, live):
    body = client.post("/api/documents/upload", files={"file": ("lab.pdf", text_pdf(["Creatinine 1.0 mg/dL (0.7-1.3)"]), "application/pdf")}).json()
    assert live["ocr"] == 1
    (entry,) = [e for e in _outside_entries() if e.after.get("purpose") == "document_read"]
    assert entry.patient_id == "pat_ravi" and entry.entity_id and entry.after["bytes"] > 0
    assert "Creatinine" not in json.dumps(entry.after)
    assert body["id"]


def test_an_intake_read_is_recorded_without_a_patient(fresh, live):
    response = fresh.post(
        "/api/intake/document", files={"file": ("old.pdf", text_pdf(["Name: Test Person", "Allergic to penicillin"]), "application/pdf")}, headers=user(ADMIN)
    )
    assert response.status_code == 200, response.text
    assert live["intake"] == 1
    (entry,) = [e for e in _outside_entries() if e.after.get("purpose") == "intake_read"]
    assert entry.patient_id is None
    assert "penicillin" not in json.dumps(entry.after)


def test_an_audio_upload_is_recorded(fresh, medibytes):
    _consent(fresh)
    response = _post(fresh)
    assert response.status_code in (200, 202), response.text
    (entry,) = [e for e in _outside_entries() if e.after.get("purpose") == "transcription_upload"]
    assert entry.after["service"] == "medibytes_transcription" and entry.after["bytes"] > 0
    assert entry.patient_id


def test_cached_mode_leaves_no_outside_entries(client):
    assert client.post("/api/notes/generate", json={"feature": "F1", "transcript": SECRET_TEXT}).status_code == 200
    assert _outside_entries() == []


def test_a_transcript_sorting_call_is_recorded(client, monkeypatch):
    from app.services import note_structure

    monkeypatch.setattr(type(live_settings), "effective_llm_mode", property(lambda _self: "live"))
    monkeypatch.setattr(note_structure, "_live", lambda text: ({"hpi": text}, []))
    from app.services import identity

    tokens = identity.set_context(SENIOR, "pat_ravi")
    db = SessionLocal()
    try:
        note, _ = note_structure.transcript_to_note(SECRET_TEXT, db)
        db.commit()
    finally:
        db.close()
        identity.reset_context(tokens)
    assert note == {"hpi": SECRET_TEXT}
    (entry,) = [e for e in _outside_entries() if e.after.get("purpose") == "transcript_to_note"]
    assert entry.after["outcome"] == "sent" and entry.after["characters"] == len(SECRET_TEXT)
    assert "warfarin" not in json.dumps(entry.after)
