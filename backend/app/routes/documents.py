from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..services import credits
from ..services.identity import acting_name, current_patient_id, require
from ..config import settings
from ..db import get_db, utcnow
from ..models import (
    Document,
    TimelineEvent,
)
from ..services.note_document import GENERATED_KIND
from ..services.ocr import DOC_TYPES, _confidence, new_document, run_ocr, sample_svg
from ..services.rules import evaluate_rules
from ..services.timeline import (
    add_audit,
    add_event,
    event_to_dict,
)
from .common import (
    UPLOAD_TYPES,
    normalize_mime,
    upload_mime,
    ConfirmFieldRequest,
    _doc_dict,
    _state,
)

router = APIRouter()
log = logging.getLogger(__name__)

# PRD credit schedule: reading a lab report or prescription is "report reading";
# radiology and discharge reports are "report analysis".
CREDIT_OPERATION = {
    "lab_report": "report_reading",
    "prescription": "report_reading",
    "radiology_report": "report_analysis",
    "discharge_summary": "report_analysis",
}


class ManualFieldRequest(BaseModel):
    name: str
    value: str
    unit: str = ""
    reference_range: str = ""
    collected_at: str = ""


def _get_document(db: Session, document_id: str) -> Document:
    document = db.get(Document, document_id)
    if not document or document.patient_id != current_patient_id():
        raise HTTPException(404, "Document not found")
    return document


def _save_fields(db: Session, document: Document, extracted: dict[str, Any], ocr_status: str) -> None:
    """Task 1: write a field edit only while the document is still open, so an edit working from a copy read
    before another request committed it cannot change the committed fields or reopen it (duplicate labs)."""
    saved = db.execute(
        update(Document)
        .where(Document.id == document.id, Document.ocr_status != "confirmed")
        .values(extracted=extracted, ocr_status=ocr_status)
        .execution_options(synchronize_session=False)
    )
    if saved.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This document is already on the timeline")
    db.refresh(document)


def _lab_flag(value: Any, reference: str) -> str:
    """high / low / normal from a range like '0.7 - 1.3', '> 90' or '< 5'; unknown when it cannot be told."""
    try:
        numeric = float(str(value).lstrip("<>").strip())
    except (TypeError, ValueError):
        return "unknown"
    text = reference.strip()
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if len(numbers) >= 2:
        low, high = numbers[0], numbers[1]
        return "low" if numeric < low else "high" if numeric > high else "normal"
    if len(numbers) == 1:
        if text.startswith(">"):
            return "normal" if numeric > numbers[0] else "low"
        if text.startswith("<"):
            return "normal" if numeric < numbers[0] else "high"
    return "unknown"


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------
@router.get("/documents")
def documents_list(encounter_id: str | None = None, include_generated: bool = False, db: Session = Depends(get_db)):
    stmt = (
        select(Document)
        .where(Document.patient_id == current_patient_id())
        .order_by(Document.uploaded_at.desc())
    )
    # Signed notes stored by the app are records, not inbound reports to review.
    if not include_generated:
        stmt = stmt.where(Document.image_kind != GENERATED_KIND)
    if encounter_id:
        stmt = stmt.where(Document.encounter_id == encounter_id)
    rows = list(db.scalars(stmt))
    return {
        "documents": [
            {**_doc_dict(document), "field_count": len((document.extracted or {}).get("fields", []))}
            for document in rows
        ]
    }


MAX_DOCUMENT_BYTES = 12 * 1024 * 1024
MAX_STORED_NAME = 100


def _stored_name(filename: str | None) -> str:
    """A safe, bounded file name: a very long name made the disk write fail (F-02)."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", filename or "upload.png")
    if len(safe) <= MAX_STORED_NAME:
        return safe
    stem, dot, ext = safe.rpartition(".")
    ext = ext[:10] if dot and stem else ""
    return safe[: MAX_STORED_NAME - len(ext) - 1] + "." + ext if ext else safe[:MAX_STORED_NAME]


# F-07: a plain def, so FastAPI runs it in its thread pool; the OCR model call (up to 60 s) and PDF parsing
# no longer hold the event loop that every other request, /api/health included, waits on.
@router.post("/documents/upload", dependencies=[Depends(require("upload_document"))])
def document_upload(
    file: UploadFile = File(...),
    doc_type: str = Form("lab_report"),
    db: Session = Depends(get_db),
):
    if doc_type not in DOC_TYPES:
        raise HTTPException(400, f"Document type must be one of: {', '.join(DOC_TYPES)}")
    mime = upload_mime(file.content_type, file.filename, default="image/png")  # before any charge or write
    patient, encounter, _ = _state(db)
    contents = file.file.read(MAX_DOCUMENT_BYTES + 1)  # F-06: never more than the limit in memory
    if len(contents) > MAX_DOCUMENT_BYTES:
        raise HTTPException(400, "File too large (max 12 MB)")
    credits.charge(db, CREDIT_OPERATION[doc_type], feature="F8")
    safe = _stored_name(file.filename)
    stored = settings.uploads_dir / f"{uuid.uuid4().hex[:10]}_{safe}"
    stored.write_bytes(contents)
    try:
        document = new_document(
            db,
            patient_id=patient.id,
            encounter_id=encounter.id,
            filename=safe,
            path=str(stored),
            mime=mime,
            image_kind="file",
            doc_type=doc_type,
        )
        run_ocr(db, document)
        db.commit()
    except BaseException:
        # F-25: no database row, so no orphan file either (the charge rolls back with the session).
        db.rollback()
        stored.unlink(missing_ok=True)
        raise
    # SUS-05: what was read stays pending until a person with confirm_document commits it; nothing goes on
    # the timeline or raises an alert at upload. The auto-commit keys stay in the response (always empty).
    outcome = {"auto_committed": False, "auto_commit_error": None, "labs": [], "events": [], "new_alerts": []}
    return {**_doc_dict(document), **outcome}


@router.get("/documents/{document_id}")
def document_detail(document_id: str, db: Session = Depends(get_db)):
    return _doc_dict(_get_document(db, document_id))


NOSNIFF = {"X-Content-Type-Options": "nosniff"}


def _serve_document(document: Document) -> Response:
    # The kind is set by server code only (uploads are always "file"), so it decides what is trusted.
    if document.image_kind == "svg":  # the fixed seed scan, drawn by the server
        return Response(
            sample_svg("Ravi Menon", "MB-1001"),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store", **NOSNIFF},
        )
    path = Path(document.path or "")
    if not path.exists():
        raise HTTPException(404, "Stored image missing")
    if document.image_kind == GENERATED_KIND:  # a note the server rendered and escaped
        return FileResponse(path, media_type=document.mime or "application/octet-stream", headers=NOSNIFF)
    mime = normalize_mime(document.mime)
    if mime in UPLOAD_TYPES:
        return FileResponse(path, media_type=mime, headers=NOSNIFF)
    # SEC-09: an upload stored before types were checked (HTML, SVG, ...) is only ever downloaded.
    return FileResponse(
        path, media_type="application/octet-stream", headers=NOSNIFF,
        filename=document.filename or path.name, content_disposition_type="attachment",
    )


@router.get("/documents/{document_id}/image")
def document_image(document_id: str, db: Session = Depends(get_db)):
    try:
        return _serve_document(_get_document(db, document_id))
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **NOSNIFF}
        raise


@router.get("/documents/{document_id}/file")
def document_file(document_id: str, db: Session = Depends(get_db)):
    """The stored file (uploaded scan or signed note), for viewing and printing."""
    return document_image(document_id, db)


@router.post("/documents/{document_id}/confirm-field", dependencies=[Depends(require("confirm_document"))])
def document_confirm_field(document_id: str, body: ConfirmFieldRequest, db: Session = Depends(get_db)):
    document = _get_document(db, document_id)
    if document.ocr_status == "confirmed":  # F-08: a committed document is closed; reopening it duplicated labs
        raise HTTPException(409, "This document is already on the timeline")
    extracted = document.extracted or {}
    fields = [dict(field) for field in extracted.get("fields", [])]
    if body.index < 0 or body.index >= len(fields):
        raise HTTPException(400, "Field index out of range")
    if body.value is not None:
        fields[body.index]["value"] = body.value
    fields[body.index]["confidence"] = 1.0
    fields[body.index]["confirmed"] = True
    status = "reviewed" if all(_confidence(field.get("confidence", 1)) >= 0.8 for field in fields) else document.ocr_status
    _save_fields(db, document, {**extracted, "fields": fields}, status)
    add_audit(
        db,
        "document_field_confirmed",
        "document",
        document.id,
        document.patient_id,
        actor_name=acting_name(),
        after={"field": fields[body.index].get("name"), "value": fields[body.index].get("value")},
    )
    db.commit()
    return _doc_dict(document)


@router.post("/documents/{document_id}/fields", dependencies=[Depends(require("confirm_document"))])
def document_add_field(document_id: str, body: ManualFieldRequest, db: Session = Depends(get_db)):
    """A person types a value read from the original; it is stored as confirmed and marked manual."""
    document = _get_document(db, document_id)
    if document.ocr_status == "confirmed":
        raise HTTPException(409, "This document is already on the timeline")
    name, value = body.name.strip(), body.value.strip()
    if not name or not value:
        raise HTTPException(400, "A name and a value are both needed")
    extracted = document.extracted or {}
    fields = [dict(field) for field in extracted.get("fields", [])]
    collected = body.collected_at.strip() or (document.uploaded_at or utcnow()).date().isoformat()
    fields.append(
        {
            "name": name,
            "value": value,
            "unit": body.unit.strip(),
            "reference_range": body.reference_range.strip(),
            "collected_at": collected,
            "confidence": 1.0,
            "page": None,
            "confirmed": True,
            "manual": True,
        }
    )
    status = "reviewed" if all(_confidence(field.get("confidence", 1)) >= 0.8 for field in fields) else "needs_confirmation"
    _save_fields(db, document, {**extracted, "document_type": document.doc_type, "fields": fields}, status)
    add_audit(
        db,
        "document_field_entered",
        "document",
        document.id,
        document.patient_id,
        actor_name=acting_name(),
        after={"field": name, "value": value, "manual": True},
    )
    db.commit()
    return _doc_dict(document)


def _commit_document(db: Session, document: Document, actor: str) -> list[TimelineEvent]:
    """Write the confirmed fields to the timeline as the event type that matches the document. Only a
    person commits (the route needs confirm_document); the upload never does (SUS-05)."""
    if document.ocr_status == "confirmed":
        raise HTTPException(409, "This document is already on the timeline")
    fields = (document.extracted or {}).get("fields", [])
    if not fields:
        raise ValueError("Nothing to commit. Type the values from the original first.")
    pending = [field for field in fields if _confidence(field.get("confidence", 1)) < 0.8]
    if pending:
        raise ValueError(
            "Confirm low-confidence fields before committing: "
            + ", ".join(str(field.get("name")) for field in pending)
        )
    # P-01: claim the document in the database, so a second commit running at the same moment (or a stale
    # copy) finds it confirmed and writes nothing, instead of a second set of lab results.
    claimed = db.execute(
        update(Document)
        .where(Document.id == document.id, Document.ocr_status != "confirmed")
        .values(ocr_status="confirmed")
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        raise HTTPException(409, "This document is already on the timeline")
    doc_type = document.doc_type or "lab_report"
    common = dict(
        patient_id=document.patient_id,
        encounter_id=document.encounter_id,
        source="F8",
        author_type="human",
        author_name=actor,
        document_id=document.id,
    )
    created: list[TimelineEvent] = []
    if doc_type == "prescription":
        for field in fields:
            drug, dose, frequency = field.get("name"), field.get("value"), field.get("reference_range", "")
            created.append(
                add_event(
                    db,
                    type="med_order",
                    title=f"Home medication - {drug} {dose} {frequency}".strip(),
                    body_text=f"{drug} {dose} {frequency} (home, active); from {document.filename}.".replace("  ", " "),
                    payload={
                        "drug": drug,
                        "dose": dose,
                        "frequency": frequency,
                        "route": "",
                        "kind": "home",
                        "status": "active",
                        "indication": "",
                        "document_id": document.id,
                        "confidence": 1.0,
                    },
                    **common,
                )
            )
    elif doc_type in ("radiology_report", "discharge_summary"):
        label = doc_type.replace("_", " ").capitalize()
        created.append(
            add_event(
                db,
                type="document_review",
                title=f"{label} reviewed - {document.filename}",
                body_text="\n".join(f"{field.get('name')}: {field.get('value')}" for field in fields),
                payload={
                    "document_type": doc_type,
                    "filename": document.filename,
                    "fields": [dict(field) for field in fields],
                    "document_id": document.id,
                    "review_status": "reviewed",
                },
                **common,
            )
        )
    else:
        for field in fields:
            value = field.get("value")
            reference = str(field.get("reference_range", ""))
            unit = field.get("unit", "")
            created.append(
                add_event(
                    db,
                    type="lab_result",
                    title=f"{field.get('name')} — {value} {unit}".strip(),
                    body_text=f"{field.get('name')}: {value} {unit} (reference {reference}); confirmed from {document.filename}.",
                    payload={
                        "name": field.get("name"),
                        "value": value,
                        "unit": unit,
                        "reference_range": reference,
                        "flag": _lab_flag(value, reference),
                        # Confirming a field is a transcription check, not a clinician's review of the result.
                        "review_status": "unreviewed",
                        "collected_at": field.get("collected_at", ""),
                        "document_id": document.id,
                        "confidence": 1.0,
                    },
                    **common,
                )
            )
    document.ocr_status = "confirmed"
    document.confirmed_by = actor
    document.confirmed_at = utcnow()
    add_audit(
        db,
        "document_confirmed",
        "document",
        document.id,
        document.patient_id,
        actor_name=actor,
        after={"events_created": [event.id for event in created], "doc_type": doc_type},
    )
    for event in created:
        add_audit(
            db,
            "timeline_committed",
            "timeline_event",
            event.id,
            document.patient_id,
            after={"type": event.type, "title": event.title, "source": "F8"},
        )
    return created


def _commit_and_evaluate(db: Session, document: Document, actor: str) -> tuple[list[TimelineEvent], list[Any]]:
    """The one commit path: write the events, then re-run the safety rules. The caller commits the session."""
    events = _commit_document(db, document, actor)
    patient, encounter, state = _state(db, document.encounter_id)
    return events, evaluate_rules(db, patient, encounter, state)


@router.post("/documents/{document_id}/commit", dependencies=[Depends(require("confirm_document"))])
def document_commit(document_id: str, db: Session = Depends(get_db)):
    document = _get_document(db, document_id)
    events, created_alerts = _commit_and_evaluate(db, document, acting_name())
    db.commit()
    dicts = [event_to_dict(event) for event in events]
    return {
        "document": _doc_dict(document),
        "labs": dicts if (document.doc_type or "lab_report") == "lab_report" else [],
        "events": dicts,
        "new_alerts": [{"id": alert.id, "rule_id": alert.rule_id, "title": alert.title} for alert in created_alerts],
    }
