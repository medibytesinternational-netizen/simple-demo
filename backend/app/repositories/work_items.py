"""Tasks and alerts: the ward's work lists. Reads only; creating and changing them stays with the services."""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Alert, Task
from .base import in_this_hospital


class TaskRepository:
    def __init__(self, db: Session):
        self.db = db

    def all(self) -> list[Task]:
        """Every task of the hospital (the hospital-wide views read these once)."""
        return list(self.db.scalars(select(Task).where(*in_this_hospital(Task))))

    def for_encounter(self, encounter_id: str, *, patient_id: str | None = None, status: str | None = None) -> list[Task]:
        """One consultation's tasks, newest first, optionally of one patient and one status."""
        stmt = select(Task).where(*in_this_hospital(Task), Task.encounter_id == encounter_id).order_by(Task.created_at.desc())
        if patient_id:
            stmt = stmt.where(Task.patient_id == patient_id)
        if status:
            stmt = stmt.where(Task.status == status)
        return list(self.db.scalars(stmt))

    def not_in_status(self, statuses: Iterable[str]) -> list[Task]:
        """Tasks whose status is none of these (the caller says which statuses count as closed)."""
        return list(self.db.scalars(select(Task).where(*in_this_hospital(Task), Task.status.notin_(list(statuses)))))

    def highest_queue_rank(self, encounter_id: str) -> int:
        """The top queue rank in one consultation; 0 when there are no tasks or no ranks."""
        top = self.db.scalar(select(func.max(Task.queue_rank)).where(*in_this_hospital(Task), Task.encounter_id == encounter_id))
        return top or 0


class AlertRepository:
    def __init__(self, db: Session):
        self.db = db

    def all(self) -> list[Alert]:
        return list(self.db.scalars(select(Alert).where(*in_this_hospital(Alert))))

    def for_encounter(self, encounter_id: str, *, patient_id: str | None = None) -> list[Alert]:
        """One consultation's alerts, newest first, optionally of one patient."""
        stmt = select(Alert).where(*in_this_hospital(Alert), Alert.encounter_id == encounter_id).order_by(Alert.created_at.desc())
        if patient_id:
            stmt = stmt.where(Alert.patient_id == patient_id)
        return list(self.db.scalars(stmt))
