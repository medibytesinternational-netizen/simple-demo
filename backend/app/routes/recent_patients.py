"""Recently viewed patients: each signed-in person's own list, newest first.

A clinical module (not in HOSPITAL_LEVEL_MODULES), so require_browsable_patient runs on the ``{patient_id}`` path
first: a patient this person may not open is refused (403) and never recorded. The person is always the session's
acting user, never a value from the request, so nobody can read or write another person's list.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..dates import HOSPITAL_TIMEZONE
from ..db import current_tenant_id, get_db
from ..models import Patient, RecentPatient
from ..services.identity import acting_user

router = APIRouter()

LIMIT = 20  # rows past this are kept but never shown: the production login cannot DELETE


@router.get("/recent-patients")
def recent_patients(db: Session = Depends(get_db)):
    """IDs and view times only; the page reads name, ward and status from the patient directory it already has."""
    rows = db.execute(
        select(RecentPatient.patient_id, RecentPatient.viewed_at)
        .join(Patient, Patient.id == RecentPatient.patient_id)  # a removed patient drops out
        .where(RecentPatient.user_id == acting_user().id)
        .order_by(RecentPatient.viewed_at.desc())
        .limit(LIMIT)
    ).all()
    return {"patients": [{"patient_id": patient_id, "viewed_at": viewed_at.isoformat()} for patient_id, viewed_at in rows]}


@router.post("/recent-patients/{patient_id}")
def record_view(patient_id: str, db: Session = Depends(get_db)):
    """Put the patient at the top of the acting user's list: one row per patient, its time moved forward."""
    table = RecentPatient.__table__
    values = {"user_id": acting_user().id, "patient_id": patient_id,
              "viewed_at": datetime.now(HOSPITAL_TIMEZONE).replace(tzinfo=None)}  # real time, like sign-in sessions
    if "tenant_id" in table.c:  # PostgreSQL: the ORM fills it on objects, not on a Core insert
        values["tenant_id"] = current_tenant_id()
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(table).values(**values)
    db.execute(statement.on_conflict_do_update(
        index_elements=[column.name for column in table.primary_key.columns],
        set_={"viewed_at": statement.excluded.viewed_at},
    ))
    db.commit()
    return {"ok": True}
