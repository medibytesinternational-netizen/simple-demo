"""Consent-gated MediBytes uploads, job polling and the Labs-tab upload."""

from __future__ import annotations

import io
import re
import wave
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditEntry, Encounter, Patient
from app.services.medibytes_note import format_note_sections

from .helpers import FakeMediBytesHTTP, discharge, text_pdf, as_user

DOCTOR = as_user("u_meera")
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
MB = 1024 * 1024
TRANSCRIPT = FakeMediBytesHTTP.TRANSCRIPT
# What the cue-word sorter makes of TRANSCRIPT (the test environment has no language-model key).
NOTE = {
    "present_illness": "Fifty two year old male, three days of fever and cough. Denies vomiting.",
    "examination_findings": "",
    "previous_diagnosis": "",
    "plan_of_management": "",
    "diet_instructions": "",
    "general_instructions": "No known drug allergy.",
}
REVIEW = [
    {"section": "present_illness", "text": "Denies vomiting."},
    {"section": "general_instructions", "text": "No known drug allergy."},
]
SENTENCE = format_note_sections(NOTE)
LAB = [
    "CITY LAB REPORT",
    "Collected: 03 Sep 2026 07:40",
    "Creatinine 1.0 mg/dL (0.7-1.3)",
    "Potassium 4.1 mmol/L (3.5-5.1)",
]


def _wav(seconds=0.1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buffer.getvalue()


def _encounter_id(client):
    return client.get("/api/meta", headers=DOCTOR).json()["encounter"]["id"]


def _consent(client):
    response = client.post(
        "/api/patients/pat_ravi/consents",
        json={"consent_type": "consultation_capture", "granted": True, "note": "test"},
        headers=DOCTOR,
    )
    assert response.status_code == 200, response.text


def _post(client, filename="visit.wav", content=None, content_type="audio/wav", *, audio_id=None, encounter_id=None, feature="F1"):
    query = f"?encounter_id={encounter_id or _encounter_id(client)}"
    if audio_id:
        query += f"&audio_id={audio_id}"
    return client.post(
        f"/api/notes/transcribe{query}",
        files={"file": (filename, content if content is not None else _wav(), content_type)},
        data={"feature": feature},
        headers=DOCTOR,
    )


def _poll(client, audio_id, encounter_id=None):
    return client.get(
        f"/api/notes/transcriptions/{audio_id}?encounter_id={encounter_id or _encounter_id(client)}", headers=DOCTOR
    )


def _balance(client):
    return client.get("/api/credits", headers=DOCTOR).json()["balance"]


def _ledger(client):
    return client.get("/api/credits", headers=DOCTOR).json()["ledger"]


def _audit(action):
    db = SessionLocal()
    try:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.action == action)).all())
    finally:
        db.close()


@pytest.fixture()
def medibytes(monkeypatch):
    return FakeMediBytesHTTP().install(monkeypatch)


def _jobs(client, encounter_id=None):
    encounter_id = encounter_id or _encounter_id(client)
    return client.get(f"/api/notes/transcriptions?encounter_id={encounter_id}", headers=DOCTOR).json()["transcriptions"]


def _event_types(client, encounter_id=None):
    query = f"?encounter_id={encounter_id}" if encounter_id else ""
    return [row["type"] for row in client.get(f"/api/patients/pat_ravi/timeline{query}&limit=500" if query else "/api/patients/pat_ravi/timeline?limit=500", headers=DOCTOR).json()["events"]]


def test_upload_requires_consent_and_does_not_spend_credits(fresh, medibytes):
    before = _balance(fresh)
    response = _post(fresh)
    assert response.status_code == 403
    assert response.json()["detail"] == "Record patient consent before capturing audio"
    assert medibytes.calls == []
    assert _balance(fresh) == before


@pytest.mark.parametrize(
    "filename,content_type",
    [("visit.pdf", "audio/wav"), ("scan", "application/pdf"), ("visit.mp4", "audio/mp4"), ("clip.aac", "audio/aac")],
)
def test_non_audio_and_unsupported_audio_uploads_are_refused(fresh, medibytes, filename, content_type):
    _consent(fresh)
    response = _post(fresh, filename, b"not-audio", content_type)
    assert response.status_code == 415
    assert "mp4" not in response.json()["detail"] and "aac" not in response.json()["detail"]
    assert medibytes.calls == []


def test_empty_and_over_25mb_audio_are_refused(fresh, medibytes):
    _consent(fresh)
    assert _post(fresh, "empty.wav", b"").status_code == 400
    response = _post(fresh, "large.wav", b"0" * (25 * MB + 1))
    assert response.status_code == 413
    assert "25 MB" in response.json()["detail"]
    assert medibytes.calls == []


def test_audio_upload_is_multipart_associated_and_charged_once(fresh, medibytes):
    _consent(fresh)
    before = _balance(fresh)
    audio = _wav()
    response = _post(fresh, "consult.webm", audio, "video/webm", audio_id="consult-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["audio_id"], body["job_status"], body["transcript"], body["job_id"]) == ("consult-1", "queued", None, "job-1")
    assert medibytes.calls[0] == ("recording.webm", "video/webm", audio)  # SUS-04: neutral name upstream
    assert before - _balance(fresh) == 2

    # Repeating a request with the same id returns the existing queued job without another upload.
    repeated = _post(fresh, "consult.webm", audio, "video/webm", audio_id="consult-1")
    assert repeated.status_code == 200
    assert len(medibytes.calls) == 1
    assert before - _balance(fresh) == 2


def test_a_recording_without_an_extension_is_named_from_its_type(fresh, medibytes):
    _consent(fresh)
    assert _post(fresh, "consultation", _wav(), "audio/webm;codecs=opus").status_code == 200
    assert medibytes.calls[0][0] == "recording.webm"  # extension from the type; neutral name (SUS-04)


def test_server_generates_unique_audio_ids(fresh, medibytes):
    _consent(fresh)
    first = _post(fresh).json()["audio_id"]
    second = _post(fresh).json()["audio_id"]
    assert first != second
    assert re.fullmatch(r"[A-Za-z0-9-]{1,64}", first)


def test_there_is_no_callback_or_redelivery_route(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="gone-1")
    assert fresh.post("/api/transcriptions/callback", json={}).status_code in {404, 405}
    path = f"/api/notes/transcriptions/gone-1/redeliver?encounter_id={_encounter_id(fresh)}"
    assert fresh.post(path, headers=DOCTOR).status_code in {404, 405}


@pytest.mark.parametrize("remote", ["receiving", "queued"])
def test_waiting_states_stay_queued(fresh, medibytes, remote):
    _consent(fresh)
    _post(fresh, audio_id="wait-1")
    medibytes.set_status("job-1", remote)
    assert _poll(fresh, "wait-1").json()["job_status"] == "queued"


@pytest.mark.parametrize("remote", ["validating", "diagnosing", "routing", "transcribing"])
def test_processing_states_show_as_running(fresh, medibytes, remote):
    _consent(fresh)
    _post(fresh, audio_id="run-1")
    medibytes.set_status("job-1", remote)
    assert _poll(fresh, "run-1").json()["job_status"] == "running"


def test_completed_job_sorts_the_transcript_into_six_sections_once_and_creates_a_draft(fresh, medibytes):
    _consent(fresh)
    encounter_id = _encounter_id(fresh)
    assert _post(fresh, audio_id="visit-1").status_code == 200
    before_events = len(_event_types(fresh, encounter_id))
    medibytes.set_success("job-1")

    done = _poll(fresh, "visit-1")
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["job_status"] == "succeeded" and body["response"] == TRANSCRIPT
    assert body["transcript"] == SENTENCE and body["note_content"] == NOTE and body["needs_review"] == REVIEW
    assert body["transcript_event_id"] and body["draft"]["feature"] == "F1"
    assert body["draft"]["created_from_event_ids"] == [body["transcript_event_id"]]
    assert body["draft"]["content"]["format"] == "opd_v2"
    assert body["draft"]["content"]["needs_review"] == REVIEW
    assert "delivery" not in body and "can_redeliver" not in body

    again = _poll(fresh, "visit-1").json()
    assert again["draft"]["id"] == body["draft"]["id"]
    assert len(_event_types(fresh, encounter_id)) == before_events + 1
    assert len(_audit("consultation_transcribed")) == 1
    event = fresh.get(f"/api/events/{body['transcript_event_id']}", headers=DOCTOR).json()
    assert event["source"] == "medibytes" and event["author_name"] == "MediBytes Transcription API"
    assert event["body_text"] == SENTENCE and event["payload"]["raw_response"] == TRANSCRIPT
    assert event["payload"]["note_content"] == NOTE


def test_a_completed_job_is_not_overwritten_by_a_later_status(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="final-1")
    medibytes.set_success("job-1")
    assert _poll(fresh, "final-1").json()["job_status"] == "succeeded"
    medibytes.set_status("job-1", "failed", error_code="model_unavailable")
    assert _poll(fresh, "final-1").json()["response"] == TRANSCRIPT


@pytest.mark.parametrize("feature", ["F2", "F3", "F4", "F9", "F11"])
def test_every_voice_feature_gets_its_own_draft_from_the_transcript(fresh, medibytes, feature):
    _consent(fresh)
    sent = _post(fresh, audio_id=f"feat-{feature.lower()}", feature=feature)
    assert sent.status_code == 200, sent.text
    medibytes.set_success("job-1")
    done = _poll(fresh, f"feat-{feature.lower()}")
    assert done.status_code == 200, done.text
    assert done.json()["draft"]["feature"] == feature


def test_discarded_recording_fails_with_a_clear_message_and_can_be_retried(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="quiet-1")
    medibytes.set_status("job-1", "discarded")
    result = _poll(fresh, "quiet-1").json()
    assert result["job_status"] == "failed" and "No speech" in result["job_error"]
    assert result["transcript"] is None and result["can_retry_upload"] is True
    assert _post(fresh, audio_id="quiet-1").status_code == 200
    assert len(medibytes.calls) == 2


@pytest.mark.parametrize(
    "code,expected",
    [("duration_exceeded", "longer than 2 minutes"), ("decode_failed", "damaged"), ("processing_timeout", "3 minutes")],
)
def test_failed_job_reports_the_reason_in_plain_words(fresh, medibytes, code, expected):
    _consent(fresh)
    _post(fresh, audio_id="bad-1")
    medibytes.set_status("job-1", "failed", error_code=code, error_detail="raw detail")
    result = _poll(fresh, "bad-1").json()
    assert result["job_status"] == "failed" and expected in result["job_error"]


def test_failed_job_with_an_unknown_code_gets_a_plain_message(fresh, medibytes, caplog):
    _consent(fresh)
    _post(fresh, audio_id="odd-1")
    medibytes.set_status("job-1", "failed", error_code="something_new", error_detail="Disk full upstream")
    with caplog.at_level("WARNING", logger="medibytes.transcription"):
        error = _poll(fresh, "odd-1").json()["job_error"]
    # SEC-15: the service's own detail is logged, not shown.
    assert error == "MediBytes could not process this recording (something_new)."
    assert "Disk full upstream" in caplog.text


def test_cancelled_job_fails_locally(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="cancel-1")
    medibytes.set_status("job-1", "cancelled")
    assert _poll(fresh, "cancel-1").json()["job_status"] == "failed"


def test_completed_with_no_text_is_reported_as_no_speech_not_saved(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="blank-1")
    medibytes.set_status("job-1", "completed", transcript="  ")
    result = _poll(fresh, "blank-1").json()
    assert result["job_status"] == "failed" and "No speech" in result["job_error"]
    assert result["transcript_event_id"] is None


def test_status_timeout_is_reported_without_losing_local_job(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="timeout-1")
    medibytes.failure_status = 504
    response = _poll(fresh, "timeout-1")
    assert response.status_code == 200
    assert "HTTP 504" in response.json()["status_check_error"]
    assert response.json()["audio_id"] == "timeout-1" and response.json()["job_status"] == "queued"


def test_audio_retry_reuses_id_after_a_missing_remote_job(fresh, medibytes):
    _consent(fresh)
    _post(fresh, audio_id="retry-1")
    del medibytes.jobs["job-1"]
    missing = _poll(fresh, "retry-1").json()
    assert missing["job_status"] == "failed" and missing["can_retry_upload"]
    retried = _post(fresh, audio_id="retry-1")
    assert retried.status_code == 200 and retried.json()["job_id"] == "job-2"
    assert len(medibytes.calls) == 2
    assert _balance(fresh) == 4998


def test_an_upload_that_could_not_reach_mediybytes_is_uploaded_again_on_retry(fresh, medibytes):
    _consent(fresh)
    medibytes.network_error = True
    failed = _post(fresh, audio_id="net-1")
    assert failed.status_code == 502 and "Could not reach" in failed.json()["detail"]
    assert "ConnectError" not in failed.json()["detail"]  # SEC-15: the exception type is logged only
    row = _jobs(fresh)[0]
    assert row["job_id"] is None and row["job_status"] == "queued"
    medibytes.network_error = False
    retried = _post(fresh, audio_id="net-1")
    assert retried.status_code == 200 and retried.json()["job_id"] == "job-1"
    assert len(medibytes.calls) == 1
    assert _balance(fresh) == 4998  # charged only for the accepted upload


def test_polling_a_never_accepted_upload_marks_it_failed_for_retry(fresh, medibytes):
    _consent(fresh)
    medibytes.network_error = True
    _post(fresh, audio_id="net-2")
    medibytes.network_error = False
    result = _poll(fresh, "net-2").json()
    assert result["job_status"] == "failed" and result["can_retry_upload"]


def test_upload_rejected_by_mediybytes_is_failed_and_reported(fresh, medibytes):
    _consent(fresh)
    before = _balance(fresh)
    medibytes.failure_status = 429
    response = _post(fresh, audio_id="busy-1")
    assert response.status_code == 429 and "busy" in response.json()["detail"]
    assert _jobs(fresh)[0]["job_status"] == "failed"
    assert _balance(fresh) == before


def test_cross_consultation_transcripts_are_not_loaded_or_generated(fresh, medibytes):
    _consent(fresh)
    db = SessionLocal()
    try:
        other_patient = Patient(id="pat_other_test", mrn="OTHER-1", name="Other Patient", age=40, sex="F")
        other_encounter = Encounter(id="enc_other_test", patient_id=other_patient.id, status="active")
        db.add_all([other_patient, other_encounter])
        db.commit()
    finally:
        db.close()

    response = _post(fresh, audio_id="wrong-scope", encounter_id="enc_other_test")
    assert response.status_code == 404
    assert medibytes.calls == []
    assert fresh.get("/api/notes/transcriptions?encounter_id=enc_other_test", headers=DOCTOR).status_code == 404


def test_draft_reuses_saved_transcript_event_without_duplicate(fresh, medibytes):
    _consent(fresh)
    encounter_id = _encounter_id(fresh)
    assert _post(fresh, audio_id="draft-1").status_code == 200
    medibytes.set_success("job-1")
    transcript = _poll(fresh, "draft-1").json()
    response = fresh.post(
        f"/api/notes/generate?encounter_id={encounter_id}",
        json={"feature": "F1", "transcript": SENTENCE, "transcript_event_id": transcript["transcript_event_id"]},
        headers=DOCTOR,
    )
    assert response.status_code == 200, response.text
    assert response.json()["draft"]["created_from_event_ids"] == [transcript["transcript_event_id"]]
    mismatch = fresh.post(
        f"/api/notes/generate?encounter_id={encounter_id}",
        json={"feature": "F1", "transcript": "Different transcript text", "transcript_event_id": transcript["transcript_event_id"]},
        headers=DOCTOR,
    )
    assert mismatch.status_code == 404
    assert len([kind for kind in _event_types(fresh) if kind == "transcript"]) == 1


def test_after_discharge_transcribe_is_locked_before_any_charge(client, medibytes):
    _consent(client)
    assert discharge(client, override={"reason": "Test discharge with open alerts"}).status_code == 200
    before, ledger = _balance(client), len(_ledger(client))
    response = _post(client)
    assert response.status_code == 409 and "locked" in response.json()["detail"]
    assert _balance(client) == before and len(_ledger(client)) == ledger
    assert medibytes.calls == []


# ---------- Shared VoiceInput and OPD transcript loading ----------

def _source(path: str) -> str:
    return (FRONTEND / path).read_text(encoding="utf-8")


def _tsx_files():
    return [p for p in FRONTEND.rglob("*") if p.suffix in {".ts", ".tsx"}]


def test_media_recorder_and_get_user_media_exist_only_in_voice_input():
    for needle in ("MediaRecorder", "getUserMedia"):
        hits = sorted(p.relative_to(FRONTEND).as_posix() for p in _tsx_files() if needle in p.read_text(encoding="utf-8"))
        assert hits == ["components/VoiceInput.tsx"], f"{needle} found in {hits}"


def test_transcribe_audio_is_called_only_from_voice_input():
    callers = sorted(
        p.relative_to(FRONTEND).as_posix()
        for p in _tsx_files()
        if re.search(r"transcribeAudio\(", p.read_text(encoding="utf-8")) and p.name != "api.ts"
    )
    assert callers == ["components/VoiceInput.tsx"]


def test_voice_input_shows_record_upload_retry_and_polling_together():
    source = _source("components/VoiceInput.tsx")
    assert "Record audio" in source and "Upload voice" in source and "Retry upload" in source
    assert 'type="file"' in source and "audio/*" in source
    assert "getTranscription" in source and "MediBytes is transcribing" in source
    assert "Record patient consent before capturing audio." in source


def test_voice_screens_share_the_api_upload_path_and_keep_their_feature():
    notes = _source("pages/Notes.tsx")
    assert notes.count("<VoiceInput") == 2
    assert 'feature="F3"' in notes and "feature={tab.feature}" in notes
    assert 'feature="F4"' in _source("features/f04/ProgressNotes.tsx")
    assert 'feature="F11"' in _source("features/f11/ReferralForm.tsx")
    assert "intakeAudio(audio" in _source("pages/NewPatient.tsx")
    api_source = _source("api.ts")
    assert '`/notes/transcribe?encounter_id=' in api_source
    assert '`/notes/transcriptions/${encodeURIComponent(audioId)}?encounter_id=' in api_source
    assert '"/progress-notes/record"' not in api_source
    assert '"/referrals/record"' not in api_source


def test_intake_and_encounter_flows_poll_for_reviewable_templates():
    api_source = _source("api.ts")
    assert "TRANSCRIPTION_POLL_MS = 5_000" in api_source
    assert "status.draft" in api_source
    assert "generateVoiceDraft" in _source("features/f04/ProgressNotes.tsx")
    assert "generateVoiceDraft" in _source("features/f11/ReferralForm.tsx")


def test_legacy_transcription_provider_is_absent_from_runtime_sources():
    repository = Path(__file__).resolve().parents[2]
    runtime_roots = (repository / "backend" / "app", repository / "frontend" / "src")
    runtime_files = [
        path
        for root in runtime_roots
        for path in root.rglob("*")
        if path.is_file() and path.suffix in {".py", ".ts", ".tsx", ".js", ".jsx"}
    ]
    legacy_references = [
        str(path.relative_to(repository))
        for path in runtime_files
        if "whisper" in path.read_text(encoding="utf-8").lower()
    ]
    assert legacy_references == []


# ---------- Labs-tab upload ----------

def test_the_labs_tab_reuses_upload_report_and_the_documents_permission():
    notes = _source("pages/Notes.tsx")
    assert 'import { uploadReport } from "../features/f08/upload";' in notes
    assert 'uploadReport(file, "lab_report")' in notes
    assert "/documents/upload" not in notes and "uploadDocument" not in notes
    assert 'useCan("upload_document")' in notes
    assert "disabled={!canUpload" in notes
    assert "Upload lab report" in notes and "Review in Documents" in notes
    assert "12 * 1024 * 1024" in notes


def test_a_lab_pdf_uploaded_as_the_labs_tab_does_is_a_lab_report_document_charged_like_f8(fresh):
    before = _balance(fresh)
    response = fresh.post(
        "/api/documents/upload",
        files={"file": ("lab.pdf", text_pdf(LAB), "application/pdf")},
        data={"doc_type": "lab_report"},
        headers=DOCTOR,
    )
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["doc_type"] == "lab_report"
    assert before - _balance(fresh) == 1
    listed = fresh.get("/api/documents", headers=DOCTOR).json()["documents"]
    assert document["id"] in [item["id"] for item in listed]
    assert listed[0]["id"] == document["id"]
    if document["ocr_status"] != "confirmed":
        committed = fresh.post(f"/api/documents/{document['id']}/commit", headers=DOCTOR)
        assert committed.status_code == 200, committed.text
    labs = fresh.get("/api/investigations", headers=DOCTOR).json()["labs"]
    by_name = {lab["name"]: lab for lab in labs}
    assert {"Creatinine", "Potassium"} <= set(by_name)
    assert all(by_name[name]["review_status"] == "unreviewed" for name in ("Creatinine", "Potassium"))
