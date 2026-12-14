"""Shared platform routes: who can act, which patients exist, and AI credits."""

from __future__ import annotations

import re


from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import Encounter, Patient
from ..config import settings
from ..services import credits, intake
from ..services.ocr import new_document, run_ocr
from ..services import identity
from ..services.identity import DIRECTORY, PERMISSIONS, acting_name, acting_user, require
from ..services.timeline import add_audit, add_event, new_id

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
# Intake: read details from an old prescription or summary before registering
# --------------------------------------------------------------------------
INTAKE_DOC_BYTES = 12 * 1024 * 1024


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


@router.get("/intake/{intake_id}", dependencies=[Depends(require("register_patient"))])
async def intake_status(intake_id: str, db: Session = Depends(get_db)):
    try:
        meta = intake.load(db, intake_id)
    except KeyError:
        raise HTTPException(404, "Intake not found") from None
    return _intake_out(meta)


def _attach_intake(db: Session, patient: Patient, encounter: Encounter, intake_id: str) -> dict:
    """Give the new patient what was captured at intake."""
    meta = intake.load(db, intake_id)
    if meta["kind"] != "document":
        # Recording at registration was removed: a doctor records the consultation, with consent, on the chart.
        raise HTTPException(400, "Only documents can be attached at registration")
    document = new_document(
        db, patient_id=patient.id, encounter_id=encounter.id, filename=meta["filename"],
        path=meta["path"], mime=meta["mime"], doc_type=meta["doc_type"],
    )
    run_ocr(db, document)
    out = {"intake_id": intake_id, "kind": "document", "document_id": document.id}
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
