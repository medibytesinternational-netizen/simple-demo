from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..repositories.work_items import AlertRepository

from ..services.identity import require
from ..services.row_lock import lock_row
from ..services.identity import acting_name, can
from ..services import policy
from ..db import get_db, utcnow
from ..models import (
    Alert,
    Document,
)
from ..services.rules import UNCONFIRMED_PREFIX, evaluate_rules
from ..services.timeline import (
    add_audit,
)
from .common import (
    _patient_encounter,
    _state,
    owned_record,
)

router = APIRouter()

RULE_IDS = ("R1", "R2", "R3", "R4", "R5", "R6")
QUALITY_NOTE = "Small sample: based on clinician dismissals."


class AlertDismissRequest(BaseModel):
    """A dismissal says why, and in which of three ways the alert was (not) useful."""

    category: Literal["false_positive", "known_and_accepted", "acted_on"]
    reason: str = Field(min_length=10)


# --------------------------------------------------------------------------
# Safety
# --------------------------------------------------------------------------
@router.get("/alerts")
def alerts(encounter_id: str | None = None, db: Session = Depends(get_db)):
    # A named consultation must be the open patient's (404 otherwise), as when none is named.
    _, encounter = _patient_encounter(db, encounter_id)
    rows = AlertRepository(db).for_encounter(encounter.id)
    return {
        "alerts": [
            {
                "id": alert.id,
                "rule_id": alert.rule_id,
                "severity": alert.severity,
                "status": alert.status,
                "title": alert.title,
                "explanation": alert.explanation,
                "recommended_action": alert.recommended_action,
                "evidence_event_ids": alert.evidence_event_ids or [],
                "acknowledged_by": alert.acknowledged_by,
                "dismissed_by": alert.dismissed_by,
                "dismissal_reason": alert.dismissal_reason,
                "dismissal_category": alert.dismissal_category,
                "resolution": alert.resolution,
                "created_at": alert.created_at.isoformat(),
                "resolved_at": alert.resolved_at.isoformat() if alert.resolved_at else None,
            }
            for alert in rows
        ],
        "open_count": sum(1 for alert in rows if alert.status == "open"),
    }


@router.get("/alerts/quality", dependencies=[Depends(require("view_insights"))])  # the Admin's MediBytes Performance data
def alert_quality(db: Session = Depends(get_db)):
    """How often each rule's alerts are useful, from clinician dismissals. Hospital-wide, all patients."""
    everything = AlertRepository(db).all()
    # UNCONFIRMED alerts (AZ-04) are about values no doctor has checked: kept out of the per-rule figures, and a
    # doctor's confirmation or rejection is never counted as auto-resolved. They are reported on their own below.
    pending = [alert for alert in everything if (alert.dedupe_key or "").startswith(UNCONFIRMED_PREFIX)]
    rows = [alert for alert in everything if not (alert.dedupe_key or "").startswith(UNCONFIRMED_PREFIX)]
    rules = []
    sample = 0
    for rule_id in RULE_IDS:
        mine = [alert for alert in rows if alert.rule_id == rule_id]
        false_positive = sum(1 for a in mine if a.dismissal_category == "false_positive")
        known = sum(1 for a in mine if a.dismissal_category == "known_and_accepted")
        acted = sum(1 for a in mine if a.dismissal_category == "acted_on")
        useful = known + acted
        categorised = useful + false_positive
        sample += categorised
        rules.append(
            {
                "rule_id": rule_id,
                "opened": len(mine),
                "open": sum(1 for a in mine if a.status == "open"),
                "false_positive": false_positive,
                "known_and_accepted": known,
                "acted_on": acted,
                "auto_resolved": sum(1 for a in mine if a.status == "resolved"),
                "precision": useful / categorised if categorised else None,
            }
        )
    return {"rules": rules, "sample_size": sample, "note": QUALITY_NOTE, "unconfirmed": _unconfirmed_summary(db, pending)}


def _unconfirmed_summary(db: Session, alerts: list[Alert]) -> dict[str, int]:
    """Raised, still open, and closed because a doctor confirmed or rejected the document's values (AZ-04)."""
    def document_of(alert: Alert) -> str:  # the key is unconfirmed:<document id>:<rule key>
        return (alert.dedupe_key or "")[len(UNCONFIRMED_PREFIX):].split(":", 1)[0]

    ids = {document_of(alert) for alert in alerts}
    documents = db.scalars(select(Document).where(Document.id.in_(ids))).all() if ids else []
    outcome = {doc.id: (doc.extracted or {}).get("result_status") for doc in documents}  # confirmed | rejected
    closed = [alert for alert in alerts if alert.status == "resolved"]
    return {
        "raised": len(alerts),
        "open": sum(1 for alert in alerts if alert.status in ("open", "acknowledged")),
        "confirmed": sum(1 for alert in closed if outcome.get(document_of(alert)) == "confirmed"),
        "rejected": sum(1 for alert in closed if outcome.get(document_of(alert)) == "rejected"),
        "dismissed": sum(1 for alert in alerts if alert.status == "dismissed"),
    }


@router.post("/alerts/evaluate", dependencies=[Depends(require("run_rules"))])
def evaluate_alerts(db: Session = Depends(get_db)):
    patient, encounter, state = _state(db)
    created = evaluate_rules(db, patient, encounter, state)
    db.commit()
    return {"created": [{"id": alert.id, "rule_id": alert.rule_id, "title": alert.title} for alert in created]}


def _open_alert(db: Session, alert_id: str) -> Alert:
    """The alert, locked, if it is still open: a second click, or a later acknowledge after a dismiss, must not
    overwrite who closed it and when."""
    alert = owned_record(db, Alert, alert_id, "Alert")
    lock_row(db, alert)
    if alert.status != "open":
        raise HTTPException(409, f"This alert is already {alert.status}")
    return alert


@router.post("/alerts/{alert_id}/acknowledge", dependencies=[Depends(require("acknowledge_alert"))])
def acknowledge_alert(alert_id: str, db: Session = Depends(get_db)):
    alert = _open_alert(db, alert_id)
    if alert.severity == "critical" and not can("acknowledge_critical_alert"):
        raise policy.refuse(policy.ROLE, f"{acting_name()} may not acknowledge a critical alert; a senior doctor must",
                             action="acknowledge_critical_alert")
    alert.status = "acknowledged"
    alert.acknowledged_by = acting_name()
    alert.resolved_at = utcnow()
    add_audit(
        db,
        "alert_acknowledged",
        "alert",
        alert.id,
        alert.patient_id,
        after={"rule_id": alert.rule_id, "status": alert.status},
    )
    db.commit()
    return {"id": alert.id, "status": alert.status}


@router.post("/alerts/{alert_id}/dismiss", dependencies=[Depends(require("dismiss_alert"))])
def dismiss_alert(alert_id: str, body: AlertDismissRequest, db: Session = Depends(get_db)):
    alert = _open_alert(db, alert_id)
    alert.status = "dismissed"
    alert.dismissed_by = acting_name()
    alert.dismissal_reason = body.reason.strip()
    alert.dismissal_category = body.category
    alert.resolved_at = utcnow()
    add_audit(
        db,
        "alert_dismissed",
        "alert",
        alert.id,
        alert.patient_id,
        actor_name=alert.dismissed_by,
        after={"rule_id": alert.rule_id, "reason": alert.dismissal_reason, "category": alert.dismissal_category},
    )
    db.commit()
    return {
        "id": alert.id,
        "status": alert.status,
        "reason": alert.dismissal_reason,
        "category": alert.dismissal_category,
    }
