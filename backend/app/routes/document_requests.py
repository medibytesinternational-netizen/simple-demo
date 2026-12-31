from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..services.identity import require
from ..services.identity import acting_name, current_patient_id
from ..services import policy
from ..db import get_db, utcnow
from ..models import (
    Document,
    DocumentRequest,
)
from ..services.revenue import claim_prep
from ..services.timeline import (
    add_audit,
    new_id,
)
from .common import (
    DocumentRequestGenerateRequest,
    MatchRequest,
    _patient_encounter,
    _request_dict,
    _state,
    owned_record,
)

router = APIRouter()


# --------------------------------------------------------------------------
# Document requests (supporting follow-up, not F10)
# --------------------------------------------------------------------------
@router.get("/document-requests")
def document_requests(encounter_id: str | None = None, db: Session = Depends(get_db)):
    # Only the open patient's requests; a named consultation must be theirs (404 otherwise).
    if encounter_id:
        _patient_encounter(db, encounter_id)
    stmt = (
        select(DocumentRequest)
        .where(DocumentRequest.patient_id == current_patient_id())
        .order_by(DocumentRequest.created_at.desc())
    )
    if encounter_id:
        stmt = stmt.where(DocumentRequest.encounter_id == encounter_id)
    rows = list(db.scalars(stmt))
    return {"requests": [_request_dict(request) for request in rows]}


@router.post("/document-requests/generate", dependencies=[Depends(require("records_request"))])
def generate_document_request(body: DocumentRequestGenerateRequest | None = None, db: Session = Depends(get_db)):
    """Supporting follow-up request for missing records or pre-authorization.

    This is deliberately separate from F10, which is the investigation/radiology
    requisition workflow. No external transmission is performed.
    """
    patient, encounter, state = _state(db)
    prep = claim_prep(db, patient, encounter, state)
    records = [item["label"] for item in prep["missing_documents"]] or ["Signed discharge summary"]
    request = DocumentRequest(
        id=new_id("req"),
        patient_id=patient.id,
        encounter_id=encounter.id,
        request_type=(body.request_type if body and body.request_type else "pre_auth"),
        records_requested=records,
        recipient="Star Health — Provider Desk",
        justification="Required before the claim pack can enter clinical review. Demo only; no transmission.",
        due_at=utcnow() + timedelta(days=3),
        status="approved",
        created_at=utcnow(),
        approved_by=acting_name(),
    )
    db.add(request)
    add_audit(
        db,
        "document_request_created",
        "document_request",
        request.id,
        patient.id,
        after={"records": records, "recipient": request.recipient},
        meta={"note": "Supporting follow-up only; no external transmission"},
    )
    db.commit()
    return {"request": _request_dict(request), "missing_documents": prep["missing_documents"]}


@router.post("/document-requests/{request_id}/export", dependencies=[Depends(require("records_request"))])
def export_document_request(request_id: str, db: Session = Depends(get_db)):
    request = owned_record(db, DocumentRequest, request_id, "Request")
    request.status = "exported"
    add_audit(
        db,
        "document_request_exported",
        "document_request",
        request.id,
        request.patient_id,
        after={"status": request.status, "recipient": request.recipient},
        meta={"note": "Demo export only; no transmission exists"},
    )
    db.commit()
    return _request_dict(request)


@router.post("/document-requests/{request_id}/match", dependencies=[Depends(require("records_request"))])
def match_document_request(request_id: str, body: MatchRequest, db: Session = Depends(get_db)):
    request = db.get(DocumentRequest, request_id)
    other_patient = request is not None and request.patient_id != current_patient_id()
    if other_patient:
        request = None  # another patient's request answers like one that does not exist
    document = db.get(Document, body.document_id)
    # Another patient's document answers like one that does not exist, so its id is never confirmed.
    if not request or not document or document.patient_id != request.patient_id:
        if other_patient or (request and document):
            raise policy.refuse(policy.OTHER_PATIENT_RECORD, "Request or document not found", status=404)
        raise HTTPException(404, "Request or document not found")
    if request.request_type == "pre_auth" and document.doc_type != "pre_auth":
        kind = str(document.doc_type or "unknown").replace("_", " ")
        raise HTTPException(
            400,
            f"A pre-authorisation request needs a pre-authorisation document. This one is a {kind}.",
        )
    request.status = "matched"
    request.matched_document_id = document.id
    add_audit(
        db,
        "document_request_matched",
        "document_request",
        request.id,
        request.patient_id,
        after={"document_id": document.id, "status": request.status},
    )
    db.commit()
    return _request_dict(request)
