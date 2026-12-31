"""Care-team access, log only (services/care_team.py): break-glass declarations and the Admin's review of would-be
denials. A clinical module, so require_browsable_patient checks the ``{patient_id}`` path first (an unregistered
patient is refused, 403, as everywhere). Nothing here refuses access to a record.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import CareTeamObservation
from ..repositories.base import in_this_hospital
from ..services import care_team, policy
from ..services.identity import acting_user, require

router = APIRouter()


class BreakGlass(BaseModel):
    model_config = ConfigDict(extra="forbid")  # ASVS 8.2.3: an unexpected field is refused (422), not silently dropped
    reason: str = Field(max_length=care_team.MAX_REASON)


@router.post("/care-team/break-glass/{patient_id}")
def declare_break_glass(patient_id: str, body: BreakGlass, db: Session = Depends(get_db)):
    """Emergency access to a patient outside one's care team, with a reason: audited, alerted, time-limited."""
    if settings.care_team_mode == "off":
        raise HTTPException(409, "Care-team access is not switched on")
    user = acting_user()
    if user.role not in settings.care_team_roles:
        raise policy.refuse(policy.CARE_TEAM_ROLE, "Break-glass is for clinical staff on care teams", action="break_glass")
    try:
        row = care_team.break_glass(db, user, patient_id, body.reason)
    except care_team.CareTeamError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"expires_at": row.expires_at.isoformat()}


@router.get("/care-team/review", dependencies=[Depends(require("review_care_team"))])
def review(db: Session = Depends(get_db)):
    """Admin: who opened which patient outside any care team (log mode), and every break-glass declaration with the
    reads made under it, for review within care_team.REVIEW_HOURS (D-AZ-15); most recent first."""
    rows = db.scalars(select(CareTeamObservation).where(*in_this_hospital(CareTeamObservation))
                      .order_by(CareTeamObservation.last_seen.desc()).limit(500)).all()
    return {"mode": settings.care_team_mode, "observations": [
        {"user_id": r.user_id, "patient_id": r.patient_id, "first_seen": r.first_seen.isoformat(),
         "last_seen": r.last_seen.isoformat(), "hits": r.hits} for r in rows],
        "review_hours": care_team.REVIEW_HOURS, "break_glass": care_team.break_glass_queue(db)}


@router.post("/care-team/break-glass/{access_id}/review", dependencies=[Depends(require("review_care_team"))])
def review_break_glass(access_id: str, db: Session = Depends(get_db)):
    """Admin: mark one break-glass declaration reviewed (AZ-05, D-AZ-15). Audited; once only; never by its declarer."""
    try:
        row = care_team.review_break_glass(db, access_id, acting_user())
    except care_team.AlreadyReviewed as exc:
        raise HTTPException(409, str(exc)) from None
    except PermissionError as exc:
        raise policy.refuse(policy.ROLE, str(exc), action="review_care_team") from None
    if row is None:
        raise HTTPException(404, "Break-glass declaration not found")
    return {"id": row.id, "reviewed_by": row.reviewed_by, "reviewed_at": row.reviewed_at.isoformat()}
