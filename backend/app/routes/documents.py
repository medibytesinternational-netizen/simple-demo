from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..errors import GENERIC_ERROR, UserFacingError
from ..services import credits, file_store, uploads
from ..services import policy
from ..services.identity import acting_name, can, current_patient_id, require
from ..db import get_db, utcnow
from ..models import (
    Document,
    TimelineEvent,
)
from ..services.lab_values import lab_flag
from ..services.note_document import GENERATED_KIND
from ..services.ocr import DOC_TYPES, new_document, run_ocr, sample_svg
from ..services.row_lock import lock_row
from ..services.rules import close_unconfirmed, evaluate_rules, evaluate_unconfirmed_labs
from ..services.timeline import (
    add_audit,
    add_event,
    event_to_dict,
)
from .common import (
    ConfirmFieldRequest,
    _doc_dict,
    _state,
)

router = APIRouter()
log = logging.getLogger(__name__)

# Actor recorded when a clean lab report is saved by the upload handler rather than by a person.
AUTO_ACTOR = "system (auto)"
# extracted["result_status"] of a Nurse's clean lab report: processed, alerts raised, no doctor yet (D-AZ-08 b).
UNCONFIRMED = "unconfirmed"
MIN_REASON = 10

# PRD credit schedule: reading a lab report or prescription is "report reading";
# radiology and discharge reports are "report analysis".
CREDIT_OPERATION = {
    "lab_report": "report_reading",
    "prescription": "report_reading",
    "radiology_report": "report_analysis",
    "discharge_summary": "report_analysis",
}


class ManualFieldRequest(BaseModel):
    name: str = Field(max_length=200)
    value: str = Field(max_length=5000)
    unit: str = Field(default="", max_length=50)
    reference_range: str = Field(default="", max_length=200)
    collected_at: str = Field(default="", max_length=64)


def _get_document(db: Session, document_id: str) -> Document:
    document = db.get(Document, document_id)
    if not document:
        raise HTTPException(404, "Document not found")
    if document.patient_id != current_patient_id():
        raise policy.refuse(policy.OTHER_PATIENT_RECORD, "Document not found", status=404)
    return document


def _lab_flag(value: Any, reference: str) -> str:
    """high / low / normal from a range like '0.7 - 1.3', '> 90' or '< 5'; unknown when it cannot be told (AUD-10)."""
    return lab_flag(value, reference)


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


@router.post("/documents/upload", dependencies=[Depends(require("upload_document"))])
def document_upload(
    file: UploadFile = File(...),
    doc_type: str = Form("lab_report"),
    db: Session = Depends(get_db),
):
    if doc_type not in DOC_TYPES:
        raise HTTPException(400, f"Document type must be one of: {', '.join(DOC_TYPES)}")
    patient, encounter, _ = _state(db)
    contents = file.file.read(12 * 1024 * 1024 + 1)
    if len(contents) > 12 * 1024 * 1024:
        raise HTTPException(400, "File too large (max 12 MB)")
    # PDF, JPEG, PNG or WEBP by name and by content; the stored type is the one read from the bytes.
    mime = uploads.document_type(file.filename, contents)
    # Checked now, charged after the outside call: the balance row is never held locked during it (as in F9).
    credits.ensure_enough(db, CREDIT_OPERATION[doc_type])
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", file.filename or "upload.png")
    key = file_store.put(db, f"{uuid.uuid4().hex[:10]}_{safe}", contents, mime)
    document = new_document(
        db,
        patient_id=patient.id,
        encounter_id=encounter.id,
        filename=safe,
        path=key,
        mime=mime,
        image_kind="file",
        doc_type=doc_type,
    )
    run_ocr(db, document)
    credits.charge(db, CREDIT_OPERATION[doc_type], feature="F8")
    # Persist the document, the OCR audit entry and the credit charge first. If the auto-commit below
    # fails, this is the state the document is left in (reviewed, nothing on the timeline).
    db.commit()
    outcome: dict[str, Any] = {
        "auto_committed": False,
        "auto_commit_error": None,
        "labs": [],
        "events": [],
        "new_alerts": [],
        "results_status": None,  # "unconfirmed" for a Nurse's clean lab report (D-AZ-08 option B)
    }
    if document.doc_type == "lab_report" and document.ocr_status == "reviewed" and not can("confirm_document"):
        # A Nurse's clean lab report (AZ-04, D-AZ-08 option B): processed and checked now, confirmed by a doctor.
        alerts = _process_unconfirmed(db, document)
        db.commit()
        outcome.update(results_status=UNCONFIRMED,
                       new_alerts=[{"id": a.id, "rule_id": a.rule_id, "title": a.title} for a in alerts])
    elif document.doc_type == "lab_report" and document.ocr_status == "reviewed":
        document_id, patient_id = document.id, document.patient_id
        try:
            events, alerts = _commit_and_evaluate(db, document, AUTO_ACTOR, auto=True)
            db.commit()
        except Exception as exc:  # the upload itself must still succeed
            db.rollback()
            log.warning("Auto-commit of document %s failed: %s", document_id, exc.__class__.__name__)
            # only text written for the user goes back: a database error can carry SQL and key values (AUD-21)
            written = getattr(exc, "detail", None) or (str(exc) if isinstance(exc, UserFacingError) else None)
            message = str(written) if written else GENERIC_ERROR
            outcome["auto_commit_error"] = message
            add_audit(
                db,
                "document_auto_commit_failed",
                "document",
                document_id,
                patient_id,
                actor_type="system",
                actor_name=AUTO_ACTOR,
                after={"error": message},
                meta={"trigger": "upload"},
            )
            db.commit()
        else:
            dicts = [event_to_dict(event) for event in events]
            outcome.update(
                auto_committed=True,
                labs=dicts,
                events=dicts,
                new_alerts=[{"id": a.id, "rule_id": a.rule_id, "title": a.title} for a in alerts],
            )
    return {**_doc_dict(document), **outcome}


@router.get("/documents/{document_id}")
def document_detail(document_id: str, db: Session = Depends(get_db)):
    return _doc_dict(_get_document(db, document_id))


@router.get("/documents/{document_id}/image")
def document_image(document_id: str, db: Session = Depends(get_db)):
    document = _get_document(db, document_id)
    if document.image_kind == "svg":
        return Response(
            sample_svg("Ravi Menon", "MB-1001"),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )
    data = file_store.get(db, document.path)
    if data is None:
        raise HTTPException(404, "Stored image missing")
    # The app's own pages (signed notes, reports) and allowed upload types open in the browser.
    # Anything else, such as a file stored before uploads were checked, is only ever a download.
    if document.image_kind == GENERATED_KIND or document.mime in uploads.DOCUMENT_TYPES:
        return Response(data, media_type=document.mime or "application/octet-stream")
    return Response(
        data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="document"'},
    )


@router.get("/documents/{document_id}/file")
def document_file(document_id: str, db: Session = Depends(get_db)):
    """The stored file (uploaded scan or signed note), for viewing and printing."""
    return document_image(document_id, db)


@router.post("/documents/{document_id}/confirm-field", dependencies=[Depends(require("confirm_document"))])
def document_confirm_field(document_id: str, body: ConfirmFieldRequest, db: Session = Depends(get_db)):
    document = _get_document(db, document_id)
    if document.ocr_status == "confirmed":
        raise HTTPException(409, "This document is already on the timeline")
    extracted = document.extracted or {}
    fields = extracted.get("fields", [])
    if body.index < 0 or body.index >= len(fields):
        raise HTTPException(400, "Field index out of range")
    before = {"field": fields[body.index].get("name"), "value": fields[body.index].get("value")}
    if body.value is not None:
        fields[body.index]["value"] = body.value
    fields[body.index]["confidence"] = 1.0
    fields[body.index]["confirmed"] = True
    document.extracted = {**extracted, "fields": [dict(field) for field in fields]}
    flag_modified(document, "extracted")
    # A Nurse's UNCONFIRMED results stay in the doctors' queue until saved or rejected, not after one field (AZ-04).
    if all(float(field.get("confidence", 1)) >= 0.8 for field in fields) and extracted.get("result_status") != UNCONFIRMED:
        document.ocr_status = "reviewed"
    add_audit(
        db,
        "document_field_confirmed",
        "document",
        document.id,
        document.patient_id,
        actor_name=acting_name(),
        # The value as read, so a correction can be told apart from a confirmation (MediBytes Performance).
        before=before,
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
    document.extracted = {**extracted, "document_type": document.doc_type, "fields": fields}
    flag_modified(document, "extracted")
    document.ocr_status = (
        "reviewed"
        if all(float(field.get("confidence", 1)) >= 0.8 for field in fields) and extracted.get("result_status") != UNCONFIRMED
        else "needs_confirmation"  # UNCONFIRMED results stay in the doctors' queue (AZ-04)
    )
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


def _process_unconfirmed(db: Session, document: Document) -> list[Any]:
    """Keep the values off the timeline, mark them UNCONFIRMED, run the safety rules on them, queue for a doctor.

    Runs once per document: a repeat (retry, double submit) finds result_status set and raises nothing new.
    """
    lock_row(db, document)
    extracted = dict(document.extracted or {})
    if extracted.get("result_status") == UNCONFIRMED:
        return []
    fields = extracted.get("fields", [])
    patient, encounter, state = _state(db, document.encounter_id)
    alerts = evaluate_unconfirmed_labs(db, patient, encounter, state, document, fields)
    document.extracted = {**extracted, "result_status": UNCONFIRMED}
    flag_modified(document, "extracted")
    document.ocr_status = "needs_confirmation"  # in every doctor's review queue until confirmed or rejected
    add_audit(
        db,
        "document_processed_unconfirmed",
        "document",
        document.id,
        document.patient_id,
        actor_type="system",
        actor_name=AUTO_ACTOR,
        after={"fields": [field.get("name") for field in fields], "alert_ids": [alert.id for alert in alerts],
               "result_status": UNCONFIRMED},
        meta={"trigger": "upload", "uploaded_by": document.uploaded_by},
    )
    return alerts


class RejectValuesRequest(BaseModel):
    reason: str = Field(max_length=500)


@router.post("/documents/{document_id}/reject-values", dependencies=[Depends(require("confirm_document"))])
def document_reject_values(document_id: str, body: RejectValuesRequest, db: Session = Depends(get_db)):
    """A doctor rejects a Nurse's UNCONFIRMED lab values (AZ-04; 409 for any other document). They leave the fields (kept in rejected_fields and the audit entry),
    so they can never be committed; the correct values are typed from the original, then saved as usual."""
    document = _get_document(db, document_id)
    lock_row(db, document)
    if document.ocr_status == "confirmed":
        raise HTTPException(409, "This document is already on the timeline")
    if (document.extracted or {}).get("result_status") != UNCONFIRMED:
        raise HTTPException(409, "Only UNCONFIRMED lab results from a nurse's upload can be rejected here")
    reason = body.reason.strip()
    if len(reason) < MIN_REASON:
        raise UserFacingError(f"Give a reason of at least {MIN_REASON} characters")
    extracted = dict(document.extracted or {})
    fields = [dict(field) for field in extracted.get("fields", [])]
    if not fields:
        raise UserFacingError("There are no extracted values to reject")
    actor = acting_name()
    rejected = [*extracted.get("rejected_fields", []),
                {"fields": fields, "rejected_by": actor, "rejected_at": utcnow().isoformat(), "reason": reason}]
    document.extracted = {**extracted, "fields": [], "rejected_fields": rejected, "result_status": "rejected"}
    flag_modified(document, "extracted")
    document.ocr_status = "needs_manual_entry"
    closed = close_unconfirmed(db, document, f"Extracted values rejected by {actor}: {reason}", actor)
    add_audit(
        db,
        "document_values_rejected",
        "document",
        document.id,
        document.patient_id,
        actor_name=actor,
        before={"fields": [{"name": f.get("name"), "value": f.get("value"), "unit": f.get("unit", "")} for f in fields],
                "result_status": extracted.get("result_status")},
        after={"reason": reason, "alerts_resolved": closed, "result_status": "rejected"},
        meta={"uploaded_by": document.uploaded_by},
    )
    db.commit()
    return _doc_dict(document)


def _commit_document(db: Session, document: Document, actor: str, *, auto: bool = False) -> list[TimelineEvent]:
    """Write the confirmed fields to the timeline as the event type that matches the document.

    ``auto`` is the upload handler saving a clean lab report: the author and audit actor are the
    system, not a person, and a single ``document_auto_committed`` entry replaces ``document_confirmed``.
    """
    lock_row(db, document)  # a double-click or retry waits here, then sees "confirmed" and gets the 409
    if document.ocr_status == "confirmed":
        raise HTTPException(409, "This document is already on the timeline")
    fields = (document.extracted or {}).get("fields", [])
    if not fields:
        raise UserFacingError("Nothing to commit. Type the values from the original first.")
    pending = [field for field in fields if float(field.get("confidence", 1)) < 0.8]
    if pending:
        raise UserFacingError(
            "Confirm low-confidence fields before committing: "
            + ", ".join(str(field.get("name")) for field in pending)
        )
    doc_type = document.doc_type or "lab_report"
    common = dict(
        patient_id=document.patient_id,
        encounter_id=document.encounter_id,
        source="F8",
        author_type="system" if auto else "human",
        author_name=actor,
        document_id=document.id,
    )
    audit_actor: dict[str, Any] = {"actor_type": "system", "actor_name": actor} if auto else {}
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
        "document_auto_committed" if auto else "document_confirmed",
        "document",
        document.id,
        document.patient_id,
        actor_name=actor,
        after={"events_created": [event.id for event in created], "doc_type": doc_type},
        **({"actor_type": "system", "meta": {"trigger": "upload", "uploaded_by": document.uploaded_by}} if auto else {}),
    )
    for event in created:
        add_audit(
            db,
            "timeline_committed",
            "timeline_event",
            event.id,
            document.patient_id,
            after={"type": event.type, "title": event.title, "source": "F8"},
            **audit_actor,
        )
    return created


def _commit_and_evaluate(
    db: Session, document: Document, actor: str, *, auto: bool = False
) -> tuple[list[TimelineEvent], list[Any]]:
    """The one commit path: write the events, then re-run the safety rules. The caller commits the session."""
    events = _commit_document(db, document, actor, auto=auto)
    if (document.extracted or {}).get("result_status") == UNCONFIRMED:
        # A doctor confirmed a Nurse's upload: the record now holds the results, and the rules below re-run on
        # them, so the UNCONFIRMED alerts close (the confirmed ones replace them; never both open).
        document.extracted = {**document.extracted, "result_status": "confirmed"}
        flag_modified(document, "extracted")
        close_unconfirmed(db, document, f"Results confirmed by {actor}; the alerts on the confirmed record replace this one.", actor)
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
