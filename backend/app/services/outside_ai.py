"""Every send of patient data to an outside AI service is recorded in the audit trail (AUD-16).

The entry names the service, the purpose, the patient and how much was sent. It never holds the text, the file or
the audio, so the audit trail does not become a second copy of the record.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from .timeline import add_audit

def llm_service() -> str:
    return settings.active_llm_provider


def record_call(
    db: Session | None,
    *,
    service: str,
    purpose: str,
    patient_id: str | None = None,
    outcome: str = "sent",
    entity_id: str = "",
    **sizes: Any,
) -> None:
    """Add the audit entry to the caller's session; the caller's own commit saves it. No session, no entry."""
    if db is None:
        return
    add_audit(
        db,
        "outside_ai_call",
        "outside_ai",
        entity_id or service,
        patient_id,
        actor_type="system",
        after={"service": service, "purpose": purpose, "patient_id": patient_id, "outcome": outcome, **sizes},
    )
