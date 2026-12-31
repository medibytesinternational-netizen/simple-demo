"""Care-team access (Phase 4, task 3), LOG ONLY: nobody is refused.

With CARE_TEAM_MODE=log, every patient-record request (the require_browsable_patient gate, identity.py) by a role in
CARE_TEAM_ROLES asks whether the person is on that patient's care team now:

* a patient assignment (cross-cover included) that has started, not ended and not been revoked;
* an encounter assignment for one of the patient's encounters;
* a ward assignment, for a patient with an active stay on that ward;
* or a break-glass access to that patient that has not expired.

When none applies, the request goes ahead exactly as before and a would-be denial is recorded in
care_team_observations (one row per person and patient, with a count), so the clinical lead can see what
enforcement would block before deciding anything. The first one per person and patient also writes a
``care_team_would_deny`` security event naming the account only: patient ids stay in the database, out of the logs.

The existing rules are unchanged: an unregistered patient is still refused by the gate (403), other patients'
records still answer 404. There is deliberately no enforcing mode: it waits for clinical approval and real
assignment data. Lists, search, Recent patients and dashboards are not filtered (see the Phase 4 report).
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import or_, select, update

from ..config import settings
from ..db import utcnow
from ..models import BreakGlassAccess, CareTeamAssignment, CareTeamObservation, Encounter, PatientRead
from ..repositories.base import in_this_hospital
from . import identity, security_events

SCOPES = ("patient", "encounter", "ward")
KINDS = ("primary", "cross_cover")
MIN_REASON, MAX_REASON = 10, 500
REVIEW_HOURS = 24  # D-AZ-15: the Admin reviews each break-glass declaration within a day


class CareTeamError(ValueError):
    pass


def _active(model, now):
    return [model.starts_at <= now, or_(model.ends_at.is_(None), model.ends_at > now), model.revoked_at.is_(None)]


def access_reason(db, user_id: str, patient_id: str, now=None) -> str | None:
    """Why this person may see this patient now (patient | encounter | ward | break_glass), or None."""
    now = now or utcnow()
    mine = [CareTeamAssignment.user_id == user_id, *_active(CareTeamAssignment, now)]
    if db.scalar(select(CareTeamAssignment.id).where(*mine, CareTeamAssignment.scope == "patient",
                                                      CareTeamAssignment.target == patient_id).limit(1)):
        return "patient"
    encounters = select(Encounter.id).where(Encounter.patient_id == patient_id)
    if db.scalar(select(CareTeamAssignment.id).where(*mine, CareTeamAssignment.scope == "encounter",
                                                      CareTeamAssignment.target.in_(encounters)).limit(1)):
        return "encounter"
    wards = select(Encounter.ward).where(Encounter.patient_id == patient_id, Encounter.status == "active",
                                         Encounter.discharged_at.is_(None), Encounter.ward.is_not(None))
    if db.scalar(select(CareTeamAssignment.id).where(*mine, CareTeamAssignment.scope == "ward",
                                                      CareTeamAssignment.target.in_(wards)).limit(1)):
        return "ward"
    if db.scalar(select(BreakGlassAccess.id).where(BreakGlassAccess.user_id == user_id,
                                                   BreakGlassAccess.patient_id == patient_id,
                                                   BreakGlassAccess.started_at <= now,
                                                   BreakGlassAccess.expires_at > now).limit(1)):
        return "break_glass"
    return None


def _ensure_observation(db, user_id: str, patient_id: str, now) -> bool:
    """Count one would-be denial; True when it is the first for this person and patient."""
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    first = db.execute(insert(CareTeamObservation).values(user_id=user_id, patient_id=patient_id, first_seen=now,
                                                          last_seen=now, hits=1).on_conflict_do_nothing()
                       .returning(CareTeamObservation.user_id)).first() is not None  # rowcount differs by driver
    if not first:
        where = [CareTeamObservation.user_id == user_id, CareTeamObservation.patient_id == patient_id]
        if hasattr(CareTeamObservation, "tenant_id"):
            where.append(CareTeamObservation.tenant_id == settings.tenant_id)
        db.execute(update(CareTeamObservation).where(*where)
                   .values(hits=CareTeamObservation.hits + 1, last_seen=now))
    return first


def observe(patient_id: str) -> None:
    """Log mode: evaluate the acting person's access to this patient and record a would-be denial. Never raises,
    never refuses."""
    if settings.care_team_mode != "log":
        return
    user_id = None
    try:
        user = identity.acting_user()
        user_id = user.id
        if user.role not in settings.care_team_roles or user.id not in identity.DIRECTORY:
            return
        from ..db import SessionLocal

        now = utcnow()
        with SessionLocal() as db:
            if access_reason(db, user.id, patient_id, now) is not None:
                return
            first = _ensure_observation(db, user.id, patient_id, now)
            db.commit()
        if first:
            security_events.record_account_event(security_events.CARE_TEAM_WOULD_DENY, account=user.id,
                                                 outcome="log_only")
    except Exception as exc:  # log mode must never decide a clinical request; the lost observation is logged
        security_events.record_account_event(security_events.CARE_TEAM_OBSERVE_FAILED, account=user_id,
                                             outcome=f"not_recorded:{type(exc).__name__}")


def break_glass(db, user: identity.User, patient_id: str, reason: str) -> BreakGlassAccess:
    """Record emergency access to one patient for BREAK_GLASS_MINUTES, with a reason; audited and alerted."""
    from . import security_alerts
    from .timeline import add_audit, new_id

    reason = (reason or "").strip()
    if not MIN_REASON <= len(reason) <= MAX_REASON:
        raise CareTeamError(f"Give a reason of {MIN_REASON} to {MAX_REASON} characters")
    from .auth import ensure_staff_row

    ensure_staff_row(db, user)  # the users row the foreign key needs
    now = utcnow()
    row = BreakGlassAccess(id=new_id("bg"), user_id=user.id, patient_id=patient_id, reason=reason, started_at=now,
                           expires_at=now + timedelta(minutes=settings.break_glass_minutes))
    db.add(row)
    add_audit(db, "break_glass", "patient", patient_id, patient_id=patient_id, actor_name=user.name, actor_id=user.id,
              meta={"minutes": settings.break_glass_minutes, "reason": reason})
    db.commit()
    security_alerts.break_glass(user.id, settings.break_glass_minutes)
    return row


class AlreadyReviewed(CareTeamError):
    pass


def break_glass_queue(db, now=None) -> list[dict]:
    """Every break-glass declaration, newest first, with its review and the reads made under it (AZ-05). Overdue:
    not reviewed REVIEW_HOURS after it started."""
    now = now or utcnow()
    rows = db.scalars(select(BreakGlassAccess).where(*in_this_hospital(BreakGlassAccess))
                      .order_by(BreakGlassAccess.started_at.desc()).limit(500)).all()
    reads: dict[str, list[dict]] = {}
    if rows:
        for read in db.scalars(select(PatientRead).where(PatientRead.break_glass_id.in_([r.id for r in rows]),
                                                         *in_this_hospital(PatientRead)).order_by(PatientRead.read_at)):
            reads.setdefault(read.break_glass_id, []).append({"route": read.route, "read_at": read.read_at.isoformat()})
    due = timedelta(hours=REVIEW_HOURS)
    return [{"id": r.id, "user_id": r.user_id, "patient_id": r.patient_id, "reason": r.reason,
             "started_at": r.started_at.isoformat(), "expires_at": r.expires_at.isoformat(),
             "reviewed_by": r.reviewed_by, "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
             "overdue": r.reviewed_at is None and now - r.started_at > due, "reads": reads.get(r.id, [])}
            for r in rows]


def review_break_glass(db, access_id: str, reviewer: identity.User) -> BreakGlassAccess | None:
    """Mark a declaration reviewed, once, by someone other than its declarer; audited. None: no such declaration."""
    from .timeline import add_audit

    row = db.scalar(select(BreakGlassAccess).where(BreakGlassAccess.id == access_id, *in_this_hospital(BreakGlassAccess))
                    .with_for_update())  # two reviewers at once: the second sees it reviewed
    if row is None:
        return None
    if row.user_id == reviewer.id:
        raise PermissionError("A break-glass declaration is reviewed by someone else")
    if row.reviewed_at is not None:
        raise AlreadyReviewed("This break-glass declaration has already been reviewed")
    row.reviewed_by, row.reviewed_at = reviewer.id, utcnow()
    add_audit(db, "break_glass_reviewed", "break_glass", row.id, patient_id=row.patient_id, actor_name=reviewer.name,
              actor_id=reviewer.id, meta={"declared_by": row.user_id})
    db.commit()
    return row


def assign(db, user_id: str, scope: str, target: str, *, granted_by: str, kind: str = "primary", hours: int | None = None,
           reason: str | None = None) -> CareTeamAssignment:
    """Record an assignment (operator command for now: who assigns in the app is a clinical decision). Audited."""
    from .timeline import add_audit, new_id

    if user_id not in identity.DIRECTORY:
        raise CareTeamError(f"Unknown staff member {user_id}")
    if scope not in SCOPES or kind not in KINDS or not target.strip() or not granted_by.strip():
        raise CareTeamError(f"scope: {', '.join(SCOPES)}; kind: {', '.join(KINDS)}; target and granted_by required")
    if hours is not None and hours <= 0:
        raise CareTeamError("hours must be positive")
    from .auth import ensure_staff_row

    ensure_staff_row(db, identity.DIRECTORY[user_id])
    now = utcnow()
    row = CareTeamAssignment(id=new_id("cta"), user_id=user_id, scope=scope, target=target.strip(), kind=kind,
                             starts_at=now, ends_at=now + timedelta(hours=hours) if hours else None,
                             granted_by=granted_by.strip(), reason=reason, created_at=now)
    db.add(row)
    add_audit(db, "care_team_assigned", "care_team_assignment", row.id,
              patient_id=row.target if scope == "patient" else None, actor_type="system",
              actor_name="Operator command line",
              meta={"user": user_id, "scope": scope, "kind": kind, "hours": hours, "granted_by": row.granted_by})
    db.commit()
    return row


def revoke(db, assignment_id: str) -> bool:
    from .timeline import add_audit

    row = db.get(CareTeamAssignment, assignment_id)
    if row is None or row.revoked_at is not None:
        return False
    row.revoked_at = utcnow()
    add_audit(db, "care_team_revoked", "care_team_assignment", row.id, actor_type="system",
              actor_name="Operator command line", meta={"user": row.user_id, "scope": row.scope})
    db.commit()
    return True
