from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..services.identity import acting_name, acting_user, can, current_patient_id, require
from ..services import auth, policy
from ..db import get_db, utcnow
from ..models import (
    Draft,
)
from ..services.drafts import (
    REVENUE_DRAFTS,
    accept_tasks,
    approve_draft,
    draft_to_dict,
    may_act_on_draft,
    refuse_if_rejected,
    reject_draft,
    require_own_events,
    revise_draft,
    update_draft,
)
from ..services.row_lock import lock_row
from ..services.rules import evaluate_rules
from ..services.timeline import (
    add_audit,
    event_to_dict,
)
from .common import (
    AcceptTasksRequest,
    ApproveRequest,
    DraftPatchRequest,
    RejectRequest,
    VerifyAllergyRequest,
    _state,
    _task_dict,
    owned_record,
)

router = APIRouter()


def _require_step(draft: Draft, step: str) -> None:
    if draft.feature in REVENUE_DRAFTS and not can("revenue_work"):
        raise HTTPException(404, "Draft not found")  # as when read: a billing draft is not confirmed to exist
    if not may_act_on_draft(draft, step):
        raise policy.refuse(policy.DRAFT_STEP, f"{acting_user().name} may not {step} this draft", action=step)


# --------------------------------------------------------------------------
# Drafts and approvals
# --------------------------------------------------------------------------
@router.get("/drafts")
def drafts(
    feature: str | None = None,
    encounter_id: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    # Drafts belong to the open patient; another patient's draft never shows here.
    stmt = select(Draft).where(Draft.patient_id == current_patient_id()).order_by(Draft.created_at.desc()).limit(limit)
    if feature:
        stmt = stmt.where(Draft.feature == feature)
    if encounter_id:
        stmt = stmt.where(Draft.encounter_id == encounter_id)
    if not can("revenue_work"):  # billing drafts (claim, leakage) are the Admin's, like every /revenue route
        stmt = stmt.where(Draft.feature.not_in(REVENUE_DRAFTS))
    rows = list(db.scalars(stmt))
    return {"drafts": [draft_to_dict(draft) for draft in rows]}


@router.get("/drafts/{draft_id}")
def draft_detail(draft_id: str, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    if draft.feature in REVENUE_DRAFTS and not can("revenue_work"):
        # Answered like an unknown id, as for another patient's draft; recorded as a refusal.
        raise policy.refuse(policy.ROLE, "Draft not found", action="revenue_work", status=404)
    return draft_to_dict(draft)


@router.patch("/drafts/{draft_id}")
def draft_patch(draft_id: str, body: DraftPatchRequest, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    _require_step(draft, "edit")
    update_draft(db, draft, body.content, body.editor)
    db.commit()
    return draft_to_dict(draft)


@router.post("/drafts/{draft_id}/verify-allergy", dependencies=[Depends(require("verify_allergy"))])
def draft_verify_allergy(draft_id: str, body: VerifyAllergyRequest, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    if draft.feature not in {"F2", "F10"}:
        raise HTTPException(400, "Allergy verification applies to the F2 admission assessment and F10 requests")
    lock_row(db, draft)  # AZ-13: the status checked below is the one after any simultaneous approve or reject
    refuse_if_rejected(draft, "verify_allergy")  # 409 (AZ-03); an approved draft keeps its 400 below
    if draft.status == "approved":
        raise HTTPException(400, "This draft is no longer open for verification")
    content = dict(draft.content or {})
    allergies = [dict(item) for item in content.get("allergies_to_verify", [])]
    match = next(
        (item for item in allergies if str(item.get("substance", "")).lower() == body.substance.lower()),
        None,
    )
    if not match:
        raise HTTPException(404, "Allergy not found in this draft")
    actor = acting_name()
    match["verified"] = True
    match["verified_by"] = actor
    match["verified_at"] = utcnow().isoformat()
    if body.source_event_id:
        require_own_events(db, draft.patient_id, [body.source_event_id])  # AZ-18: never another patient's event
        match["source_event_id"] = body.source_event_id
    content["allergies_to_verify"] = allergies
    draft.content = content
    draft.status = "human_edited"
    draft.edited_by = actor
    draft.updated_at = utcnow()
    flag_modified(draft, "content")
    add_audit(
        db,
        "allergy_verified",
        "draft",
        draft.id,
        draft.patient_id,
        actor_name=actor,
        after={
            "substance": body.substance,
            "source_event_id": match.get("source_event_id"),
        },
    )
    db.commit()
    return draft_to_dict(draft)


@router.post("/drafts/{draft_id}/approve")
def draft_approve(draft_id: str, body: ApproveRequest, request: Request, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    _require_step(draft, "approve")
    if draft.feature == "F9":  # signing the discharge summary (D-AZ-14; off unless REAUTH_CLINICAL_SIGNING=on)
        auth.require_password_for_clinical_signing(request)
    # The signer is the acting user and the time is the server's; body.approved_by is never used.
    event = approve_draft(db, draft, body.content, override=body.override)
    patient, encounter, state = _state(db, draft.encounter_id)
    created_alerts = evaluate_rules(db, patient, encounter, state)
    db.commit()
    return {
        "draft": draft_to_dict(draft),
        "event": event_to_dict(event) if event else None,
        "new_alerts": [{"id": alert.id, "rule_id": alert.rule_id, "title": alert.title} for alert in created_alerts],
    }


@router.post("/drafts/{draft_id}/revise")
def draft_revise(draft_id: str, db: Session = Depends(get_db)):
    """Edit a signed note: returns a new draft with its content. Signing that draft updates the timeline."""
    draft = owned_record(db, Draft, draft_id, "Draft")
    _require_step(draft, "edit")
    revision = revise_draft(db, draft)
    db.commit()
    return draft_to_dict(revision)


@router.post("/drafts/{draft_id}/reject")
def draft_reject(draft_id: str, body: RejectRequest, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    _require_step(draft, "reject")
    reject_draft(db, draft, body.reason, body.actor)
    db.commit()
    return draft_to_dict(draft)


@router.post("/drafts/{draft_id}/accept-tasks", dependencies=[Depends(require("accept_tasks"))])
def draft_accept_tasks(draft_id: str, body: AcceptTasksRequest, db: Session = Depends(get_db)):
    draft = owned_record(db, Draft, draft_id, "Draft")
    tasks = accept_tasks(db, draft, body.indices, body.actor)
    db.commit()
    return {"tasks": [_task_dict(task) for task in tasks]}
