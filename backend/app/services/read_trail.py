"""Patient read trail (authorization AZ-06, decision D-AZ-09): who opened which patient's record, through which
route, to the minute, and the break-glass declaration in force at the time (AZ-05).

Written by the patient gate (identity.require_browsable_patient) for every staff request that names a patient. One
row per person, patient, route, minute and break-glass declaration; the application login may only add rows
(db_roles.FIXED_TABLES), and nothing deletes them until the hospital approves a retention period. No IP address or
User-Agent is kept.

Recording never refuses a clinical request: a failure is logged as the security event ``read_trail_failed`` (account
and error class only: no patient id, route or message) and the request goes on; the first failure in a window also
raises a ``read_trail_failures`` alert (security_alerts.read_trail_failed, no database needed). The insert runs on a
second pooled connection, so when the pool is exhausted a request can wait up to the pool timeout (30 s) before the
failure is logged. A read that fails to record is lost from the trail: it is not kept elsewhere for a later retry,
since a spool would put patient ids outside the database.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from . import identity, security_events
from ..config import settings
from ..models import BreakGlassAccess, PatientRead

def record(patient_id: str, route: str) -> None:
    """Add a read row for the acting staff member. Never raises."""
    user_id = None
    try:
        user = identity.acting_user()
        user_id = user.id
        from ..db import utcnow

        now = utcnow()
        _insert(user_id, patient_id, route, now.replace(second=0, microsecond=0), now)
    except Exception as exc:  # the trail must never block care; the failure itself is recorded (class name only)
        security_events.record_account_event(security_events.READ_TRAIL_FAILED, account=user_id,
                                             outcome=f"not_recorded:{type(exc).__name__}")


def _insert(user_id: str, patient_id: str, route: str, minute: datetime, now: datetime) -> None:
    from ..db import SessionLocal
    from ..repositories.base import in_this_hospital

    with SessionLocal() as db:
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        break_glass_id = db.scalar(select(BreakGlassAccess.id).where(
            BreakGlassAccess.user_id == user_id, BreakGlassAccess.patient_id == patient_id,
            BreakGlassAccess.started_at <= now, BreakGlassAccess.expires_at > now,
            *in_this_hospital(BreakGlassAccess)).order_by(BreakGlassAccess.started_at.desc()).limit(1)) or ""
        values = {"user_id": user_id, "patient_id": patient_id, "route": route[:200], "read_at": minute,
                  "break_glass_id": break_glass_id}
        if hasattr(PatientRead, "tenant_id"):
            values["tenant_id"] = settings.tenant_id
        db.execute(insert(PatientRead).values(**values).on_conflict_do_nothing())
        db.commit()
