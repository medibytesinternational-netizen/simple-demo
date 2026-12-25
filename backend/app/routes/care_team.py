"""Care-team access, log only (services/care_team.py): break-glass declarations and the Admin's review of would-be
denials. A clinical module, so require_browsable_patient checks the ``{patient_id}`` path first (an unregistered
patient is refused, 403, as everywhere). Nothing here refuses access to a record.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import CareTeamObservation
from ..services import care_team
from ..services.identity import ADMIN, acting_user

router = APIRouter()


class BreakGlass(BaseModel):
    reason: str = Field(max_length=care_team.MAX_REASON)


@router.post("/care-team/break-glass/{patient_id}")
def declare_break_glass(patient_id: str, body: BreakGlass, db: Session = Depends(get_db)):
    """Emergency access to a patient outside one's care team, with a reason: audited, alerted, time-limited."""
    if settings.care_team_mode == "off":
        raise HTTPException(409, "Care-team access is not switched on")
    user = acting_user()
    if user.role not in settings.care_team_roles:
        raise HTTPException(403, "Break-glass is for clinical staff on care teams")
    try:
        row = care_team.break_glass(db, user, patient_id, body.reason)
    except care_team.CareTeamError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"expires_at": row.expires_at.isoformat()}


@router.get("/care-team/review")
def review(db: Session = Depends(get_db)):
    """Admin: who opened which patient outside any care team (log mode), most recent first."""
    if acting_user().role != ADMIN:
        raise HTTPException(403, "Only an Admin can review care-team access")
    rows = db.scalars(select(CareTeamObservation).order_by(CareTeamObservation.last_seen.desc()).limit(500)).all()
    return {"mode": settings.care_team_mode, "observations": [
        {"user_id": r.user_id, "patient_id": r.patient_id, "first_seen": r.first_seen.isoformat(),
         "last_seen": r.last_seen.isoformat(), "hits": r.hits} for r in rows]}
