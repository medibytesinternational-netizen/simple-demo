"""Persistence, API synchronization and encounter scoping for MediBytes audio jobs."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from anyio import from_thread

from .. import clock
from ..integrations import medibytes_transcription
from ..models import Draft, Encounter, Patient, TimelineEvent
from ..models_ext.transcription import TranscriptionJob
from . import credits, outside_ai
from . import policy
from .context import create_transcript_event
from .row_lock import lock_row
from .medibytes_note import format_note_sections, note_segments
from .note_structure import transcript_to_note
from .timeline import add_audit

JOB_STATES = {"queued", "running", "succeeded", "failed"}
AUDIO_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
VOICE_FEATURES = {"F1", "F2", "F3", "F4", "F9", "F11"}
TITLES = {
    "F1": "Consultation",
    "F2": "Admission dictation",
    "F3": "Ward-round dictation",
    "F4": "Progress note dictation",
    "F9": "Discharge dictation",
    "F11": "Referral dictation",
}


def safe_audio_id(value: str) -> str:
    """Local recording ids are letters, digits and hyphens only (they appear in URLs and file names)."""
    candidate = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in value)
    candidate = candidate.strip("-")[:64]
    if not candidate or not AUDIO_ID_RE.fullmatch(candidate):
        raise HTTPException(422, "audio_id must contain 1-64 letters, numbers or hyphens")
    return candidate


def get_job(db: Session, audio_id: str, patient: Patient, encounter: Encounter) -> TranscriptionJob:
    job = db.get(TranscriptionJob, audio_id)
    if job and job.patient_id != patient.id:
        raise policy.refuse(policy.OTHER_PATIENT_RECORD, "Transcription not found for the selected consultation",
                            status=404)
    if not job or job.encounter_id != encounter.id:
        raise HTTPException(404, "Transcription not found for the selected consultation")
    return job


def get_intake_job(db: Session, intake_id: str) -> TranscriptionJob:
    job = db.scalars(select(TranscriptionJob).where(TranscriptionJob.intake_id == intake_id)).first()
    if not job:
        raise HTTPException(404, "Intake transcription not found")
    return job


def list_jobs(db: Session, patient: Patient, encounter: Encounter) -> list[TranscriptionJob]:
    return list(
        db.scalars(
            select(TranscriptionJob)
            .where(TranscriptionJob.patient_id == patient.id, TranscriptionJob.encounter_id == encounter.id)
            .order_by(TranscriptionJob.created_at.desc(), TranscriptionJob.audio_id)
        )
    )


def charge_once(db: Session, job: TranscriptionJob) -> None:
    if job.credit_charged:
        return
    credits.charge(
        db,
        "voice_note",
        feature=job.feature or "F1",
        mode="medibytes",
        patient_id=job.patient_id,
        actor=job.submitted_by,
    )
    job.credit_charged = True


def _fail(job: TranscriptionJob, message: str) -> None:
    job.job_status = "failed"
    job.job_error = message


def _load_json(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def save_transcript(db: Session, job: TranscriptionJob, transcript: str | None) -> TimelineEvent | None:
    """Keep MediBytes' raw transcript and its six-section note once. Encounter jobs get a transcript event;
    intake jobs wait for patient registration."""
    if job.job_status == "succeeded" and job.raw_response:
        return db.get(TimelineEvent, job.transcript_event_id) if job.transcript_event_id else None
    text = (transcript or "").strip()
    if not text:
        _fail(job, "No speech was found in the recording.")
        return None
    note, review = transcript_to_note(text, db)  # slow (a model call): done before the lock is taken
    lock_row(db, job)  # an overlapping poll that got here first has saved it; then this one stops
    if job.job_status == "succeeded" and job.raw_response:
        return db.get(TimelineEvent, job.transcript_event_id) if job.transcript_event_id else None
    job.raw_response = text
    job.note_content = json.dumps(note, ensure_ascii=False)
    job.needs_review = json.dumps(review, ensure_ascii=False)
    job.job_status, job.job_error = "succeeded", None
    charge_once(db, job)
    if job.intake_id:
        return None

    from .timeline import get_encounter, get_patient

    patient = get_patient(db, job.patient_id)
    encounter = get_encounter(db, job.encounter_id)
    if encounter.patient_id != patient.id:
        raise HTTPException(409, "Transcription association no longer matches its consultation")
    feature = job.feature if job.feature in VOICE_FEATURES else "F1"
    event = create_transcript_event(
        db, patient, encounter, feature, format_note_sections(note), f"MediBytes {TITLES[feature]} · {job.audio_id[:8]}"
    )
    event.payload = {
        "feature": feature,
        "segments": note_segments(note),
        "note_content": note,
        "needs_review": review,
        "raw_response": text,
        "audio_id": job.audio_id,
        "role": job.role,
    }
    event.source = "medibytes"
    event.author_type = "model"
    event.author_name = "MediBytes Transcription API"
    event.approved_by = None
    event.occurred_at = job.created_at
    job.transcript_event_id = event.id
    add_audit(
        db,
        "consultation_transcribed",
        "patient",
        patient.id,
        patient.id,
        actor_type="model",
        actor_name="MediBytes Transcription API",
        after={"characters": len(text), "encounter_id": encounter.id, "audio_id": job.audio_id, "feature": feature},
        meta={"mode": "medibytes", "transcript_event_id": event.id, "source": "status", "sections": len(note)},
    )
    return event


def apply_api_status(db: Session, job: TranscriptionJob, payload: dict[str, Any]) -> None:
    """Fold one GET /api/v1/transcriptions/{id} reply into the local record."""
    state = payload.get("status")
    if job.job_status != "succeeded":
        if state in {"succeeded", "completed"}:
            save_transcript(db, job, payload.get("transcript"))
        elif state == "discarded":
            _fail(job, "No speech was found in the recording.")
        elif state in {"failed", "cancelled"}:
            error = payload.get("error")
            code = payload.get("error_code")
            _fail(
                job,
                (error.strip() if isinstance(error, str) and error.strip() else None)
                or medibytes_transcription.ERROR_MESSAGES.get(code)
                or payload.get("error_detail")
                or f"MediBytes could not process this recording ({code or state}).",
            )
        elif state in medibytes_transcription.RUNNING_STATES:
            job.job_status = "running"
        elif state in {"receiving", "queued"}:
            job.job_status = "queued"
    job.last_status_checked_at = clock.now()


def job_to_dict(db: Session, job: TranscriptionJob, *, status_check_error: str | None = None) -> dict[str, Any]:
    event = db.get(TimelineEvent, job.transcript_event_id) if job.transcript_event_id else None
    event_payload = (event.payload or {}) if event else {}
    note_content = event_payload.get("note_content") or _load_json(job.note_content, None)
    review = event_payload.get("needs_review")
    if review is None:
        review = _load_json(job.needs_review, [])
    return {
        "audio_id": job.audio_id,
        "intake_id": job.intake_id,
        "encounter_id": job.encounter_id,
        "feature": job.feature or "F1",
        "role": job.role,
        "filename": job.upload_filename,
        "job_id": job.job_id,
        "job_status": job.job_status,
        "job_error": job.job_error,
        "transcript": event.body_text if event else (format_note_sections(note_content) if note_content else None),
        "note_content": note_content,
        "needs_review": review,
        "response": job.raw_response,
        "transcript_event_id": event.id if event else None,
        "draft_id": job.draft_id,
        "credit_charged": job.credit_charged,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "status_check_error": status_check_error,
    }


def create_report_draft(db: Session, job: TranscriptionJob) -> Draft | None:
    """Create the feature report once the transcript has been saved and sorted into its six sections."""
    if job.intake_id or not job.transcript_event_id or job.job_status != "succeeded":
        return None
    if job.draft_id:
        return db.get(Draft, job.draft_id)

    event = db.get(TimelineEvent, job.transcript_event_id)
    if not event:
        return None
    for draft in db.scalars(
        select(Draft).where(
            Draft.patient_id == job.patient_id,
            Draft.encounter_id == job.encounter_id,
            Draft.feature == job.feature,
        ).order_by(Draft.created_at.desc())
    ):
        if event.id in (draft.created_from_event_ids or []):
            job.draft_id = draft.id
            db.commit()
            return draft

    note = (event.payload or {}).get("note_content") or _load_json(job.note_content, None)
    if not isinstance(note, dict):
        return None
    from .drafts import create_draft
    from .report_templates import generate_report_template
    from .timeline import get_encounter, get_patient

    patient = get_patient(db, job.patient_id)
    encounter = get_encounter(db, job.encounter_id)
    content, llm_call = generate_report_template(
        db,
        job.feature,
        note,
        (event.payload or {}).get("needs_review") or _load_json(job.needs_review, []),
        event.id,
    )
    if job.feature == "F4" and job.role:
        content["role"] = job.role
    lock_row(db, job)  # after the slow template call; an overlapping poll may have made the draft meanwhile
    if job.draft_id:
        return db.get(Draft, job.draft_id)
    draft = create_draft(
        db,
        feature=job.feature,
        patient=patient,
        encounter=encounter,
        content=content,
        llm_call=llm_call,
        created_from_event_ids=[event.id],
        voice_template=True,
    )
    job.draft_id = draft.id
    db.commit()
    return draft


def submit_transcription(
    db: Session,
    *,
    audio_id: str,
    patient_id: str | None,  # None only for an intake recording in the clinical schema (it has intake_id)
    encounter_id: str | None,
    feature: str,
    filename: str,
    content_type: str,
    audio: bytes,
    submitted_by: str,
    role: str | None = None,
    intake_id: str | None = None,
) -> dict[str, Any]:
    """Create a local association and submit through the sole MediBytes HTTP client. Runs in a worker thread
    (plain-def routes), so the database and storage work never blocks the event loop; only the HTTP call is
    handed to it (anyio.from_thread.run)."""
    if feature not in VOICE_FEATURES:
        raise HTTPException(422, f"Voice is not available for {feature}")
    upload_name = medibytes_transcription.upload_filename(filename, content_type)
    if not upload_name:
        raise HTTPException(415, "Unsupported audio type. Upload wav, flac, mp3, m4a, ogg or webm.")
    if len(audio) > medibytes_transcription.MAX_AUDIO_BYTES:
        raise HTTPException(413, "Audio too large (max 25 MB)")
    audio_id = safe_audio_id(audio_id)
    existing = db.get(TranscriptionJob, audio_id)
    if existing:
        if (existing.patient_id, existing.encounter_id, existing.feature, existing.intake_id, existing.role) != (patient_id, encounter_id, feature, intake_id, role):
            raise HTTPException(409, "audio_id is already associated with another recording")
        # A job without a MediBytes job_id was never accepted upstream, so it is uploaded again.
        if existing.job_status == "succeeded" or (existing.job_status in {"queued", "running"} and existing.job_id):
            return job_to_dict(db, existing)
        existing.upload_filename = upload_name
        existing.content_type = content_type
        existing.job_status = "queued"
        existing.job_error = None
    else:
        existing = TranscriptionJob(
            audio_id=audio_id,
            patient_id=patient_id,
            encounter_id=encounter_id,
            feature=feature,
            role=role,
            intake_id=intake_id,
            upload_filename=upload_name,
            content_type=content_type,
            submitted_by=submitted_by,
            job_status="queued",
        )
        db.add(existing)

    if credits.status(db)["balance"] < credits.SCHEDULE["voice_note"] and not existing.credit_charged:
        db.rollback()
        raise HTTPException(402, "Voice note needs 2 credits; add a pack to continue.")

    # Commit the association before upload so the recording is attached even if the upload fails.
    db.commit()
    try:
        acknowledgement = from_thread.run(medibytes_transcription.upload_audio, existing.upload_filename, content_type, audio)
    except medibytes_transcription.MediBytesRequestError as exc:
        if not isinstance(exc, medibytes_transcription.NotApproved):  # a refused upload sent nothing
            outside_ai.record_call(db, service="medibytes_transcription", purpose="transcription_upload", patient_id=patient_id,
                                   entity_id=existing.audio_id, outcome=f"failed_{exc.status_code}", bytes=len(audio))
        existing.job_error = str(exc)
        # shortcut: a timed-out upload may still have created a job upstream (MediBytes has no idempotency key);
        # the retry makes a second job and the first is orphaned. Upgrade if MediBytes adds client-supplied ids.
        if exc.status_code not in {502, 504}:
            existing.job_status = "failed"
        db.commit()
        raise HTTPException(exc.status_code, str(exc)) from exc

    outside_ai.record_call(db, service="medibytes_transcription", purpose="transcription_upload", patient_id=patient_id,
                           entity_id=existing.audio_id, bytes=len(audio))
    existing.job_id = acknowledgement["job_id"]
    existing.job_status = "queued"
    charge_once(db, existing)
    db.commit()
    return job_to_dict(db, existing)


def refresh_transcription_status(db: Session, job: TranscriptionJob) -> str | None:
    """Poll MediBytes and synchronize the local record, returning a non-fatal poll error."""
    if job.job_status in {"succeeded", "failed"}:
        return None
    if not job.job_id:
        # The upload was never accepted, so there is nothing to poll; let the user retry it.
        _fail(job, job.job_error or "The recording was not accepted by MediBytes. Upload it again.")
        db.commit()
        return None
    status_error = None
    try:
        payload = from_thread.run(medibytes_transcription.get_job, job.job_id)
        apply_api_status(db, job, payload)  # already off the event loop (worker thread)
    except medibytes_transcription.MediBytesRequestError as exc:
        status_error = str(exc)
        job.last_status_checked_at = clock.now()
        if exc.status_code == 404:
            _fail(job, "MediBytes no longer has this recording. Upload it again.")
    db.commit()
    return status_error
