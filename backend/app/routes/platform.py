"""Shared platform routes: who can act, which patients exist, and AI credits."""

from __future__ import annotations

import re

from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import Encounter, Patient
from ..config import settings
from ..dates import HOSPITAL_TIMEZONE
from ..services import credits, intake
from ..services.context import create_transcript_event
from ..services.drafts import create_draft
from ..services.ocr import new_document, run_ocr
from ..services import identity
from ..services.identity import DIRECTORY, PERMISSIONS, acting_name, acting_user, require
from ..services.timeline import add_audit, add_event, new_id
from ..services.medibytes_note import format_note_sections, note_segments
from ..services.report_templates import generate_report_template
from ..integrations.medibytes_transcription import MAX_AUDIO_BYTES
from ..services.transcription import (
    get_intake_job,
    refresh_transcription_status,
    safe_audio_id,
    submit_transcription,
)

router = APIRouter()


class PackRequest(BaseModel):
    size: int


class PatientCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    age: int = Field(ge=0, le=130)
    sex: str = Field(min_length=1, max_length=20)
    phone: str | None = None
    allergies: list[str] = Field(default_factory=list)
    no_known_allergies: bool = False
    problems: list[str] = Field(default_factory=list)
    # Recording / document read at intake: attached to the new patient once registered.
    intake_ids: list[str] = Field(default_factory=list)


def user_dict(user) -> dict:
    return {"id": user.id, "name": user.name, "role": user.role, "home": user.home}


def allowed_actions(user=None) -> list[str]:
    role = (user or acting_user()).role
    return sorted(action for action, roles in PERMISSIONS.items() if role in roles)


@router.get("/users")
def users():
    return {"users": [user_dict(user) for user in identity.USERS], "acting": user_dict(acting_user())}


@router.get("/patients")
def patients(db: Session = Depends(get_db)):
    rows = db.scalars(select(Patient).order_by(Patient.name)).all()
    encounters = db.scalars(select(Encounter).order_by(Encounter.admitted_at.desc())).all()
    latest: dict[str, Encounter] = {}
    for encounter in encounters:
        latest.setdefault(encounter.patient_id, encounter)
    return {
        "patients": [
            {
                "id": patient.id,
                "mrn": patient.mrn,
                "name": patient.name,
                "age": patient.age,
                "sex": patient.sex,
                "ward": latest[patient.id].ward if patient.id in latest else None,
                "bed": latest[patient.id].bed if patient.id in latest else None,
                "encounter_status": latest[patient.id].status if patient.id in latest else None,
            }
            for patient in rows
        ]
    }


def _next_mrn(db: Session) -> str:
    numbers = [int(m.group(1)) for mrn in db.scalars(select(Patient.mrn)) if (m := re.fullmatch(r"MB-(\d+)", mrn or ""))]
    return f"MB-{max(numbers, default=1000) + 1}"


@router.post("/patients", dependencies=[Depends(require("register_patient"))])
def register_patient(body: PatientCreate, db: Session = Depends(get_db)):
    """Register a patient and open an OPD visit, so recordings and documents have a home."""
    name = " ".join(body.name.split())
    allergies = [a.strip() for a in body.allergies if a.strip()]
    for intake_id in dict.fromkeys(body.intake_ids):
        try:
            meta = intake.load(db, intake_id)
        except KeyError:
            raise HTTPException(404, f"Intake {intake_id} not found") from None
        if meta.get("attached_to"):
            raise HTTPException(409, "That recording or document is already attached to a patient")
        if meta["status"] != "ready":
            raise HTTPException(409, "Wait until the recording or document has been read")
    if allergies and body.no_known_allergies:
        raise HTTPException(422, "Choose either the listed allergies or no known drug allergies, not both")
    if not allergies and not body.no_known_allergies:
        raise HTTPException(422, "Record the allergies or confirm no known drug allergies")
    duplicate = db.scalars(
        select(Patient).where(func.lower(Patient.name) == name.lower(), Patient.age == body.age)
    ).first()
    if duplicate:
        raise HTTPException(409, f"{duplicate.name} ({duplicate.mrn}) is already registered with this age")

    patient = Patient(
        id=new_id("pat"),
        mrn=_next_mrn(db),
        name=name,
        age=body.age,
        sex=body.sex,
        allergies=allergies,
        problems=[p.strip() for p in body.problems if p.strip()],
    )
    encounter = Encounter(
        id=new_id("enc"),
        patient_id=patient.id,
        kind="OPD",
        ward="OPD",
        attending=acting_name(),
        admitted_at=utcnow(),
        status="active",
    )
    db.add_all([patient, encounter])
    db.flush()
    allergy_text = ", ".join(allergies) if allergies else "No known drug allergies"
    event = add_event(
        db,
        patient_id=patient.id,
        encounter_id=encounter.id,
        type="registration",
        title=f"Registered {patient.name} ({patient.mrn}), OPD visit opened",
        body_text=f"{patient.age} y, {patient.sex}. Allergies: {allergy_text}.",
        payload={
            "mrn": patient.mrn,
            "age": patient.age,
            "sex": patient.sex,
            "phone": body.phone or "",
            "allergies": allergies,
            "no_known_allergies": body.no_known_allergies,
            "problems": patient.problems,
            "visit": "OPD",
        },
        source="registration",
        approved_by=acting_name(),
    )
    add_audit(db, "patient_registered", "patient", patient.id, patient.id, after={"mrn": patient.mrn, "encounter_id": encounter.id, "event_id": event.id})
    attached = [_attach_intake(db, patient, encounter, intake_id) for intake_id in dict.fromkeys(body.intake_ids)]
    db.commit()
    return {
        "patient": {"id": patient.id, "mrn": patient.mrn, "name": patient.name, "age": patient.age, "sex": patient.sex, "allergies": allergies},
        "encounter": {"id": encounter.id, "kind": encounter.kind, "status": encounter.status},
        "attached": attached,
    }


# --------------------------------------------------------------------------
# Intake: read details from the recording or an old prescription before registering
# --------------------------------------------------------------------------
INTAKE_DOC_BYTES = 12 * 1024 * 1024
INTAKE_AUDIO_BYTES = MAX_AUDIO_BYTES


def _intake_out(meta: dict) -> dict:
    return {
        "intake_id": meta["id"],
        "kind": meta["kind"],
        "filename": meta["filename"],
        "status": meta["status"],
        "fields": meta.get("fields") or {},
        "method": meta.get("method"),
        "error": meta.get("error"),
        "doc_type": meta.get("doc_type"),
        "preview": meta.get("preview"),
        "values": meta.get("values") or [],
        "note_content": meta.get("note_content"),
        "needs_review": meta.get("needs_review") or [],
    }


@router.post("/intake/document", dependencies=[Depends(require("register_patient"))])
async def intake_document(file: UploadFile = File(...), doc_type: str = Form("auto"), db: Session = Depends(get_db)):
    """An old prescription or discharge summary: read the patient's details from it."""
    if doc_type != "auto" and doc_type not in intake.DOC_TYPES:
        raise HTTPException(422, "Unknown document type")
    contents = await file.read(INTAKE_DOC_BYTES + 1)
    if len(contents) > INTAKE_DOC_BYTES:
        raise HTTPException(413, "File too large (max 12 MB)")
    if not contents:
        raise HTTPException(400, "The file is empty")
    mime = file.content_type or "application/octet-stream"
    name = (file.filename or "document").lower()
    is_image = mime.startswith("image/")
    if not (is_image or mime == "application/pdf" or name.endswith(".pdf")):
        raise HTTPException(415, "Upload a PDF or a photo of the document")
    credits.charge(db, "report_reading", feature="F8", mode=settings.effective_llm_mode)
    meta = intake.create(db, "document", file.filename or "document", mime, contents, doc_type=doc_type)
    text = intake.document_text(contents, mime, file.filename or "")
    if doc_type == "auto":
        # No type is asked for: a page of medicines is a prescription, anything else a discharge summary.
        doc_type = meta["doc_type"] = intake.guess_doc_type(text, file.filename or "")
    fields, method = intake.extract("document", text, (contents, mime) if is_image else None)
    from ..services.ocr import parse_report

    values = parse_report(doc_type, [text] if text else [], utcnow().date().isoformat()).get("fields", []) if text else []
    meta.update(status="ready", fields=fields, method=method, text_found=bool(text),
                values=[{"name": v.get("name"), "value": v.get("value"), "unit": v.get("unit", ""),
                         "reference_range": v.get("reference_range", "")} for v in values])
    if not fields:
        meta["error"] = "No details could be read. Type them in the form; the document is still attached."
    intake.save(db, meta)
    add_audit(db, "intake_document_read", "intake", meta["id"], None, after={"fields": sorted(fields), "method": method, "doc_type": doc_type})
    db.commit()
    return _intake_out(meta)


@router.post("/intake/audio", dependencies=[Depends(require("register_patient"))])
async def intake_audio(file: UploadFile = File(...), consent: bool = Form(False), db: Session = Depends(get_db)):
    """The consultation recording, taken with consent before registration. It pre-fills the form now
    and becomes the OPD draft once the patient is registered."""
    from .notes import _looks_like_audio

    if not consent:
        raise HTTPException(403, "Record the patient's consent before capturing audio")
    if not _looks_like_audio(file.filename, file.content_type):
        raise HTTPException(415, "That file is not audio. Upload wav, flac, mp3, m4a, ogg or webm.")
    contents = await file.read(INTAKE_AUDIO_BYTES + 1)
    if len(contents) > INTAKE_AUDIO_BYTES:
        raise HTTPException(413, "Audio too large (max 25 MB)")
    if not contents:
        raise HTTPException(400, "The audio file is empty")
    meta = intake.create(
        db, "audio", file.filename or "consultation.webm", file.content_type or "audio/webm", contents,
        consent_by=acting_name(), consent_at=utcnow().isoformat(),
    )
    audio_id = safe_audio_id(meta["id"])
    # No patient exists yet. The clinical schema keeps patient keys real: the job has no patient and
    # points at its intake_captures row instead (committed with the job). SQLite keeps its placeholder.
    clinical = settings.clinical_pg_schema
    if clinical:
        _record_intake_capture(db, meta)
    # Keep the recording even if the upload below rolls the session back (for example, no credits left).
    db.commit()
    try:
        job = await submit_transcription(
            db,
            audio_id=audio_id,
            patient_id=None if clinical else f"intake:{meta['id']}",
            encounter_id=None if clinical else "",
            feature="F1",
            filename=meta["filename"],
            content_type=meta["mime"],
            audio=contents,
            submitted_by=acting_name(),
            intake_id=meta["id"],
        )
    except HTTPException as exc:
        meta.update(status="failed", error=str(exc.detail), audio_id=audio_id)
        intake.save(db, meta)
        db.commit()
        raise
    meta["audio_id"] = audio_id
    meta["status"] = "running"
    intake.save(db, meta)
    add_audit(db, "intake_audio_submitted", "intake", meta["id"], None, actor_type="model", actor_name="MediBytes Transcription API", after={"audio_id": audio_id, "consent_by": meta["consent_by"]})
    db.commit()
    return _intake_out(meta)


@router.get("/intake/{intake_id}", dependencies=[Depends(require("register_patient"))])
async def intake_status(intake_id: str, db: Session = Depends(get_db)):
    try:
        meta = intake.load(db, intake_id)
    except KeyError:
        raise HTTPException(404, "Intake not found") from None
    if meta["kind"] == "audio" and meta["status"] == "running":
        job = get_intake_job(db, intake_id)
        await refresh_transcription_status(db, job)
        if job.job_status == "failed":
            meta.update(status="failed", error=job.job_error or "The recording could not be processed")
        elif job.job_status == "succeeded" and job.note_content:
            from ..services.transcription import job_to_dict
            result = job_to_dict(db, job)
            note = result.get("note_content") or {}
            content, _ = generate_report_template(db, "F1", note, result.get("needs_review") or [], "")
            # Details the patient stated aloud (name, age, allergies) pre-fill the registration form.
            fields, method = intake.extract("audio", job.raw_response or "")
            meta.update(
                status="ready",
                note_content=note,
                needs_review=result.get("needs_review") or [],
                fields=fields,
                method=method,
                preview=content,
            )
        intake.save(db, meta)
        db.commit()
    return _intake_out(meta)


def _record_intake_capture(db: Session, meta: dict) -> None:
    """Clinical schema: the capture as an intake_captures row, which a transcription job may reference
    before the patient exists. shortcut: the row records only creation and use; meta.json keeps the live
    status (running, ready, failed) until intake itself moves into the table."""
    consent_at = meta.get("consent_at")
    db.execute(
        text("""
            INSERT INTO intake_captures (tenant_id, id, kind, filename, mime, path, consent_by, consent_at)
            VALUES (:tenant_id, :id, :kind, :filename, :mime, :path, :consent_by, :consent_at)
        """),
        {
            "tenant_id": settings.tenant_id, "id": meta["id"], "kind": meta["kind"],
            "filename": meta.get("filename"), "mime": meta.get("mime"),
            # The stored_files key, like every stored path in the clinical schema.
            "path": meta["path"],
            "consent_by": meta.get("consent_by"),
            # meta.json holds hospital wall time; a bare string would be read in the session's zone.
            "consent_at": datetime.fromisoformat(consent_at).replace(tzinfo=HOSPITAL_TIMEZONE) if consent_at else None,
        },
    )


def _attach_intake(db: Session, patient: Patient, encounter: Encounter, intake_id: str) -> dict:
    """Give the new patient what was captured at intake."""
    meta = intake.load(db, intake_id)
    if meta["kind"] == "document":
        document = new_document(
            db, patient_id=patient.id, encounter_id=encounter.id, filename=meta["filename"],
            path=meta["path"], mime=meta["mime"], doc_type=meta["doc_type"],
        )
        run_ocr(db, document)
        out = {"intake_id": intake_id, "kind": "document", "document_id": document.id}
    else:
        consent_by = meta.get("consent_by") or acting_name()
        add_event(
            db, patient_id=patient.id, encounter_id=encounter.id, type="consent",
            title="Consent for consultation capture",
            body_text=f"Granted before the recording at registration; recorded by {consent_by}.",
            payload={"consent_type": "consultation_capture", "granted": True, "note": "Given at registration, before recording"},
            source="consent", approved_by=consent_by,
        )
        job = get_intake_job(db, intake_id)
        note = meta.get("note_content") or {}
        formatted = format_note_sections(note)
        event = create_transcript_event(db, patient, encounter, "F1", formatted, "Consultation (MediBytes API)")
        event.payload = {
            **(event.payload or {}),
            "audio_id": job.audio_id,
            "note_content": note,
            "needs_review": meta.get("needs_review") or [],
            "segments": note_segments(note),
            "raw_response": job.raw_response,
        }
        event.source = "medibytes"
        event.author_type = "model"
        event.author_name = "MediBytes Transcription API"
        event.approved_by = None
        job.transcript_event_id = event.id
        content, llm_call = generate_report_template(db, "F1", note, meta.get("needs_review") or [], event.id)
        draft = create_draft(db, feature="F1", patient=patient, encounter=encounter, content=content, llm_call=llm_call, created_from_event_ids=[event.id])
        job.draft_id = draft.id
        out = {"intake_id": intake_id, "kind": "audio", "draft_id": draft.id}
    meta["attached_to"] = patient.id
    if settings.clinical_pg_schema:  # a document capture has no row; the UPDATE then changes nothing
        db.execute(
            text("UPDATE intake_captures SET patient_id = :patient_id, status = 'used' WHERE tenant_id = :tenant_id AND id = :id"),
            {"patient_id": patient.id, "tenant_id": settings.tenant_id, "id": intake_id},
        )
    intake.save(db, meta)
    add_audit(db, "intake_attached", "intake", intake_id, patient.id, after=out)
    return out


@router.get("/credits")
def credit_status(db: Session = Depends(get_db)):
    return credits.status(db)


@router.post("/credits/packs", dependencies=[Depends(require("buy_credits"))])
def credit_pack(body: PackRequest, db: Session = Depends(get_db)):
    result = credits.add_pack(db, body.size)
    db.commit()
    return result


__all__ = ["router", "allowed_actions", "user_dict", "DIRECTORY"]
