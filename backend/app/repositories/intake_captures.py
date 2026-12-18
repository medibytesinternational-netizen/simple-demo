"""Registration intake captures (clinical PostgreSQL schema only).

The clinical schema keeps patient keys real, so a capture made before the patient exists is a row here, and a
transcription job points at it. There is no ORM model and SQLite has no such table: on SQLite every method does
nothing (``available`` is False), exactly as the callers used to check. All statements are raw SQL and all name the
hospital, so even a login that ignores row-level security touches only this hospital's rows.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import settings
from ..dates import HOSPITAL_TIMEZONE
from ..db import current_tenant_id


class IntakeCaptureRepository:
    def __init__(self, db: Session):
        self.db = db

    @property
    def available(self) -> bool:
        return settings.clinical_pg_schema

    def record(self, meta: dict) -> None:
        """The capture as a row. meta.json keeps the live status (running, ready, failed); the row records creation and use."""
        if not self.available:
            return
        consent_at = meta.get("consent_at")
        self.db.execute(
            text("""
                INSERT INTO intake_captures (tenant_id, id, kind, filename, mime, path, consent_by, consent_at)
                VALUES (:tenant_id, :id, :kind, :filename, :mime, :path, :consent_by, :consent_at)
            """),
            {
                "tenant_id": current_tenant_id(), "id": meta["id"], "kind": meta["kind"],
                "filename": meta.get("filename"), "mime": meta.get("mime"),
                "path": meta["path"],  # the stored_files key, like every stored path in the clinical schema
                "consent_by": meta.get("consent_by"),
                # meta.json holds hospital wall time; a bare string would be read in the session's zone.
                "consent_at": datetime.fromisoformat(consent_at).replace(tzinfo=HOSPITAL_TIMEZONE) if consent_at else None,
            },
        )

    def mark_used(self, intake_id: str, patient_id: str) -> None:
        """The capture now belongs to this patient. A document capture has no row, so then nothing changes."""
        if self.available:
            self.db.execute(
                text("UPDATE intake_captures SET patient_id = :patient_id, status = 'used' WHERE tenant_id = :tenant_id AND id = :id"),
                {"patient_id": patient_id, "tenant_id": current_tenant_id(), "id": intake_id},
            )

    def clear(self) -> None:
        """Every capture of this hospital (the demo reset)."""
        if self.available:
            self.db.execute(text("DELETE FROM intake_captures WHERE tenant_id = :tenant_id"), {"tenant_id": current_tenant_id()})

    def purge_for(self, removed_patient_ids: list[str]) -> None:
        """Captures never attached, or attached to a removed patient, with the transcription jobs that point at
        them (those jobs have no patient_id of their own)."""
        if not self.available:
            return
        params = {"gone": removed_patient_ids, "tenant_id": current_tenant_id()}
        doomed = "SELECT id FROM intake_captures WHERE tenant_id = :tenant_id AND (patient_id IS NULL OR patient_id = ANY(:gone))"
        self.db.execute(text(f"DELETE FROM transcription_jobs WHERE tenant_id = :tenant_id AND intake_id IN ({doomed})"), params)
        self.db.execute(text(f"DELETE FROM intake_captures WHERE tenant_id = :tenant_id AND id IN ({doomed})"), params)
