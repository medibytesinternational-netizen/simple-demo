"""Hospital-system link: receive FHIR from the HMS/EMR, report the link's state, retry sends."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import config
from ..db import get_db
from ..integrations import outbox
from ..integrations.ingest import ingest_bundle
from ..services.identity import User, require

router = APIRouter()


class FhirIngestRequest(BaseModel):
    system: str = Field(min_length=1, max_length=80)  # feed name; must be in MEDIBYTES_INTEGRATION_SYSTEMS
    bundle: dict[str, Any]
    mrn: str | None = None  # only for a bundle that has no Patient resource


@router.post("/ingest/fhir")
def ingest_fhir(body: FhirIngestRequest, actor: User = Depends(require("ingest")), db: Session = Depends(get_db)):
    system = body.system.strip()
    # The feed name becomes the stored source (fhir:<name>), so only configured names are accepted.
    if system not in config.settings.integration_systems:
        raise HTTPException(403, "This feed name is not allowed for the hospital system link")
    if body.bundle.get("resourceType") != "Bundle":
        raise HTTPException(400, "The body must contain a FHIR Bundle")
    result = ingest_bundle(db, system, body.bundle, body.mrn, actor=actor)
    db.commit()
    return result


@router.get("/integrations/status")
def integration_status(db: Session = Depends(get_db)):
    return outbox.status(db)


@router.post("/integrations/outbox/retry", dependencies=[Depends(require("ingest"))])
def retry_outbox(db: Session = Depends(get_db)):
    result = outbox.retry(db)
    db.commit()
    return result
