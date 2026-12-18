from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..config import settings
from ..db import get_db, utcnow
from ..services.identity import require
from ..services.identity import acting_name
from ..models import (
    Alert,
    TimelineEvent,
)
from ..services.timeline import (
    add_audit,
    add_event,
    event_to_dict,
)
from .common import (
    _state,
    owned_record,
)

router = APIRouter()


@router.get("/investigations")
def investigations(encounter_id: str | None = None, db: Session = Depends(get_db)):
    _, _, state = _state(db, encounter_id)
    return {
        "labs": state["latest_labs"],
        "unreviewed": state["unreviewed_labs"],
        "reviewed_count": len(state["latest_labs"]) - len(state["unreviewed_labs"]),
    }


@router.post("/labs/{event_id}/review", dependencies=[Depends(require("review_lab"))])
def review_lab(event_id: str, db: Session = Depends(get_db)):
    event = owned_record(db, TimelineEvent, event_id, "Event")
    if event.type != "lab_result":
        raise HTTPException(400, "Event is not a laboratory result")
    before = dict(event.payload or {})
    if settings.clinical_pg_schema:
        # Events are write-once, so a review is its own event; review events are permanent too, so
        # an already-reviewed result is answered as it is, without a second event or audit entry.
        already = db.scalar(
            select(TimelineEvent.id).where(
                TimelineEvent.patient_id == event.patient_id,
                TimelineEvent.type == "result_review",
                TimelineEvent.payload["reviewed_event_id"].as_string() == event.id,
            ).limit(1)
        )
        if already:
            return {"event": {**event_to_dict(event), "payload": {**before, "review_status": "reviewed"}}}
        add_event(
            db,
            patient_id=event.patient_id,
            encounter_id=event.encounter_id,
            type="result_review",
            subtype="lab",
            title=f"Reviewed {before.get('name') or 'laboratory result'}",
            payload={"reviewed_event_id": event.id, "review_status": "reviewed"},
            source="result_review",
            author_type="human",
            author_name=acting_name(),
            approved_by=acting_name(),
        )
        reviewed_event = event_to_dict(event)
        reviewed_event["payload"] = {**before, "review_status": "reviewed"}
    else:
        event.payload = {**before, "review_status": "reviewed"}
        flag_modified(event, "payload")
        reviewed_event = event_to_dict(event)
    add_audit(
        db,
        "lab_reviewed",
        "timeline_event",
        event.id,
        event.patient_id,
        before=before,
        after=reviewed_event["payload"],  # the stored lab payload is unchanged in clinical mode
    )
    # Only this lab's alert: key rule:R3:<lab name> (or its per-patient variant) with this result as evidence.
    r3_key = f"rule:R3:{str(before.get('name', '')).lower()}"
    alerts = list(
        db.scalars(
            select(Alert).where(
                Alert.status == "open",
                Alert.rule_id == "R3",
                Alert.patient_id == event.patient_id,
                Alert.dedupe_key.in_([r3_key, f"{r3_key}@{event.patient_id}"]),
            )
        )
    )
    for alert in alerts:
        if event.id in (alert.evidence_event_ids or []):
            alert.status = "acknowledged"
            alert.acknowledged_by = acting_name()
            alert.resolved_at = utcnow()
            add_audit(
                db,
                "alert_acknowledged",
                "alert",
                alert.id,
                event.patient_id,
                after={"reason": "Result reviewed", "lab_event_id": event.id},
            )
    db.commit()
    return {"event": reviewed_event}
