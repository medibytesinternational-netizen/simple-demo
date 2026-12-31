from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..errors import UserFacingError
from .. import clock
from ..audit_chain import make_checkpoint, verify_chain
from ..config import settings
from ..db import get_db, utcnow
from ..db_roles import login_can_delete
from ..models import (
    Alert,
    AuditEntry,
    Document,
    Draft,
    Encounter,
    InvestigationRequest,
    LLMCall,
    Patient,
    Referral,
    Task,
)
from ..seed import reset_demo
from ..services import auth, credits, identity
from ..services.drafts import REVENUE_DRAFTS
from ..services.medicines import unresolved_discrepancies
from ..services.my_work import my_work
from ..services.revenue import claim_prep, leakage
from ..services.timeline import (
    get_state,
    list_events,
    prefetched,
)
from .common import (
    _audit_dict,
    _state,
)

router = APIRouter()


# --------------------------------------------------------------------------
# Dashboard and audit
# --------------------------------------------------------------------------
def _recent_audit(db: Session, statement) -> list[dict]:
    """Audit entries are for whoever holds view_audit (the Admin): the Senior's dashboard carries none."""
    if not identity.can("view_audit"):
        return []
    return [_audit_dict(entry) for entry in db.scalars(statement)]


# Billing figures on the dashboards are for whoever holds revenue_work (the Admin), like every /revenue route
# (authorization assessment AZ-07): the Senior's dashboard keeps the clinical and queue counts only.
BILLING_FIGURES = ("revenue_at_risk", "leakage_identified")


def _without_billing(payload: dict) -> dict:
    """The dashboard as the acting person may see it: billing blocks and counts removed without revenue_work."""
    if identity.can("revenue_work"):
        return payload
    payload.pop("claim", None)
    for figure in BILLING_FIGURES:
        payload.get("illustrative", {}).pop(figure, None)
    for counts in (payload.get("operational"), payload.get("summary"), *payload.get("patients", [])):
        if counts is not None:
            counts.pop("claim_gaps", None)
    return payload


@router.get("/hospital/dashboard", dependencies=[Depends(identity.require("view_dashboard"))])
def hospital_dashboard_view(db: Session = Depends(get_db)):
    return _without_billing(hospital_dashboard(db))


# What the Patient list and search show; billing and queue counts stay on the dashboard.
PATIENT_LIST_FIELDS = (
    "patient_id", "name", "mrn", "age", "sex", "kind", "ward", "bed", "encounter_status",
    "open_alerts", "critical_alerts", "overdue_tasks", "flags", "browsable",
)


@router.get("/hospital/patients")
def hospital_patients(db: Session = Depends(get_db)):
    """The patient-list rows of the dashboard, for every role's Patient list and search."""
    return {"patients": [{key: row[key] for key in PATIENT_LIST_FIELDS} for row in hospital_dashboard(db)["patients"]]}


@router.get("/my-work", dependencies=[Depends(identity.require("work_task"))])
def my_work_view(db: Session = Depends(get_db)):
    """The signed-in clinician's work across every patient (Senior, Junior doctor, Nurse). Read only; each part
    appears only for a role that already holds its permission (services/my_work.py)."""
    return my_work(db)


def hospital_dashboard(db: Session) -> dict:
    """Hospital-scoped operational queue for F14.

    This is deliberately a queue view, not a clinical decision surface. Every
    row is a real database record; the counts come from the demo clock.
    """
    with prefetched(db):  # one set of hospital-wide reads, not ~7 queries per patient
        return _hospital_dashboard(db)


def _by_patient(items) -> dict[str, list]:
    out: dict[str, list] = {}
    for item in items:
        out.setdefault(item.patient_id, []).append(item)
    return out


def _hospital_dashboard(db: Session) -> dict:
    patients = list(db.scalars(select(Patient).order_by(Patient.name)))
    encounters = list(db.scalars(select(Encounter).order_by(Encounter.admitted_at.desc())))
    everything = db.info["prefetch"]["all"]  # loaded once by prefetched(), which hospital_dashboard opened
    tasks, alerts, documents = everything["tasks"], everything["alerts"], everything["documents"]
    draft_rows = select(Draft)
    if not identity.can("revenue_work"):  # billing drafts are the Admin's, and not in anyone else's counts
        draft_rows = draft_rows.where(Draft.feature.not_in(REVENUE_DRAFTS))
    drafts = list(db.scalars(draft_rows))
    referrals = list(db.scalars(select(Referral)))
    investigations = list(db.scalars(select(InvestigationRequest)))
    now = utcnow()

    encounters_of, alerts_of, tasks_of, drafts_of = _by_patient(encounters), _by_patient(alerts), _by_patient(tasks), _by_patient(drafts)
    documents_of, referrals_of, investigations_of = _by_patient(documents), _by_patient(referrals), _by_patient(investigations)

    def latest_encounter(patient_id: str) -> Encounter | None:
        patient_encounters = encounters_of.get(patient_id, [])
        active = next((item for item in patient_encounters if item.status == "active"), None)
        if active:
            return active
        # After discharge, keep the episode that just ended rather than an older
        # closed ICU stay with a later admission timestamp.
        return max(
            patient_encounters,
            key=lambda item: item.discharged_at or item.admitted_at,
            default=None,
        )

    # The claim block is about the demo patient, not whoever X-Patient-Id names: this view is
    # hospital-wide. Pin the patient (keeping the acting user) while it is computed.
    tokens = identity.set_context(identity.acting_user().id, identity.DEFAULT_PATIENT_ID)
    try:
        primary = _encounter_dashboard(None, db)
    finally:
        identity.reset_context(tokens)
    rows = []
    ward_counts: dict[str, int] = {}
    active_encounters = [item for item in encounters if item.status == "active"]
    for encounter in active_encounters:
        ward_counts[encounter.ward or "Unassigned"] = ward_counts.get(encounter.ward or "Unassigned", 0) + 1

    for patient in patients:
        encounter = latest_encounter(patient.id)
        patient_alerts = [item for item in alerts_of.get(patient.id, []) if item.status == "open"]
        patient_tasks = [item for item in tasks_of.get(patient.id, []) if item.status not in {"completed", "cancelled"}]
        patient_overdue = [
            item for item in patient_tasks if item.due_at and item.due_at < now
        ]
        patient_escalated = [item for item in patient_tasks if (item.escalation_level or 0) > 0]
        patient_drafts = [
            item
            for item in drafts_of.get(patient.id, [])
            if item.status in {"draft_ready", "human_edited", "model_unavailable"}
        ]
        patient_docs = [
            item
            for item in documents_of.get(patient.id, [])
            if item.ocr_status in {"needs_confirmation", "pending"}
        ]
        patient_referrals = [
            item for item in referrals_of.get(patient.id, []) if item.status in {"queued", "sent", "acknowledged"}
        ]
        patient_investigations = [
            item for item in investigations_of.get(patient.id, []) if item.status == "approved"
        ]
        patient_draft_discharges = [
            item
            for item in drafts_of.get(patient.id, [])
            if item.feature == "F9"
            and item.status in {"draft_ready", "human_edited"}
        ]
        discrepancies = 0
        if encounter:
            discrepancies = len(
                unresolved_discrepancies(db, patient, encounter, get_state(db, patient, encounter))
            )
        claim_gaps = 0
        if patient.id == identity.DEFAULT_PATIENT_ID:
            claim_gaps = primary["operational"]["claim_gaps"]
        flags = []
        if any(item.severity == "critical" for item in patient_alerts):
            flags.append("critical alert")
        if patient_overdue:
            flags.append("overdue task")
        if patient_escalated:
            flags.append("escalated")
        if patient_drafts:
            flags.append("draft review")
        if patient_referrals:
            flags.append("referral open")
        if patient_draft_discharges:
            flags.append("discharge draft")
        if discrepancies:
            flags.append("medicine discrepancy")
        rows.append(
            {
                "patient_id": patient.id,
                "name": patient.name,
                "mrn": patient.mrn,
                "age": patient.age,
                "sex": patient.sex,
                "encounter_id": encounter.id if encounter else None,
                "kind": encounter.kind if encounter else None,
                "ward": encounter.ward if encounter else None,
                "bed": encounter.bed if encounter else None,
                "encounter_status": encounter.status if encounter else "no encounter",
                "browsable": True,  # is_browsable() asks whether the patient row exists, and this row came from that table
                "open_alerts": len(patient_alerts),
                "critical_alerts": sum(1 for item in patient_alerts if item.severity == "critical"),
                "overdue_tasks": len(patient_overdue),
                "escalated_tasks": len(patient_escalated),
                "pending_tasks": len(patient_tasks),
                "pending_drafts": len(patient_drafts),
                "draft_discharges": len(patient_draft_discharges),
                "medicine_discrepancies": discrepancies,
                "pending_documents": len(patient_docs),
                "open_referrals": len(patient_referrals),
                "pending_investigations": len(patient_investigations),
                "claim_gaps": claim_gaps,
                "flags": flags,
            }
        )

    overdue_total = sum(1 for item in tasks if item.status not in {"completed", "cancelled"} and item.due_at and item.due_at < now)
    open_alert_total = sum(1 for item in alerts if item.status == "open")
    critical_alert_total = sum(1 for item in alerts if item.status == "open" and item.severity == "critical")
    escalated_total = sum(
        1
        for item in tasks
        if item.status not in {"completed", "cancelled"} and (item.escalation_level or 0) > 0
    )
    pending_draft_total = sum(
        1 for item in drafts if item.status in {"draft_ready", "human_edited", "model_unavailable"}
    )
    pending_document_total = sum(1 for item in documents if item.ocr_status in {"needs_confirmation", "pending"})
    pending_referral_total = sum(1 for item in referrals if item.status in {"queued", "sent", "acknowledged"})
    pending_investigation_total = sum(1 for item in investigations if item.status == "approved")
    recent_audit = _recent_audit(db, select(AuditEntry).order_by(AuditEntry.created_at.desc()).limit(12))
    return {
        "hospital": {"name": "MediBytes Demo Hospital", "as_of": now.isoformat()},
        "summary": {
            "active_encounters": len(active_encounters),
            "patients": len(patients),
            "wards": ward_counts,
            "pending_drafts": pending_draft_total,
            "pending_tasks": sum(row["pending_tasks"] for row in rows),
            "draft_discharges": sum(row["draft_discharges"] for row in rows),
            "medicine_discrepancies": sum(row["medicine_discrepancies"] for row in rows),
            "overdue_tasks": overdue_total,
            "escalated_tasks": escalated_total,
            "open_alerts": open_alert_total,
            "critical_alerts": critical_alert_total,
            "pending_documents": pending_document_total,
            "open_referrals": pending_referral_total,
            "pending_investigations": pending_investigation_total,
            "claim_gaps": primary["operational"]["claim_gaps"],
            "discharge_reviews": sum(
                1
                for item in drafts
                if item.feature == "F9" and item.status in {"draft_ready", "human_edited", "model_unavailable"}
            ),
        },
        "patients": rows,
        "claim": primary["claim"],
        "illustrative": primary["illustrative"],
        "recent_audit": recent_audit,
    }


# The patient gate here too: these read one patient's record, so a named patient is checked and read-trailed (AZ-06)
@router.get("/dashboard", dependencies=[Depends(identity.require("view_dashboard")), Depends(identity.require_browsable_patient)])
def dashboard(encounter_id: str | None = None, db: Session = Depends(get_db)):
    return _without_billing(_encounter_dashboard(encounter_id, db))


def _encounter_dashboard(encounter_id: str | None, db: Session) -> dict:
    patient, encounter, state = _state(db, encounter_id)
    prep = claim_prep(db, patient, encounter, state)
    leak = leakage(db, patient, encounter, state)
    events = list_events(db, patient.id, encounter.id, approved_only=True, device_limit=1000)
    drafts_approved = db.scalar(
        select(func.count(Draft.id)).where(Draft.encounter_id == encounter.id, Draft.status == "approved")
    ) or 0
    drafts_total = db.scalar(
        select(func.count(Draft.id)).where(Draft.encounter_id == encounter.id)
    ) or 0
    open_alerts = sum(1 for alert in state["alerts"] if alert["status"] == "open")
    dismissed_alerts = sum(1 for alert in state["alerts"] if alert["status"] == "dismissed")
    tasks = state["tasks"]
    overdue = sum(
        1
        for task in tasks
        if task["due_at"]
        and task["status"] not in {"completed", "cancelled"}
        and task["due_at"] < utcnow().isoformat()
    )
    pending_docs = sum(1 for document in state["documents"] if document["ocr_status"] in {"needs_confirmation", "pending"})
    llm_calls = list(db.scalars(select(LLMCall).order_by(LLMCall.created_at.desc()).limit(200)))
    avg_latency = int(sum(call.latency_ms or 0 for call in llm_calls) / len(llm_calls)) if llm_calls else 0
    recent_audit = _recent_audit(
        db, select(AuditEntry).where(AuditEntry.patient_id == patient.id).order_by(AuditEntry.created_at.desc()).limit(10)
    )
    return {
        "patient": {"name": patient.name, "mrn": patient.mrn},
        "encounter": {"status": encounter.status, "ward": encounter.ward, "bed": encounter.bed},
        "operational": {
            "timeline_events": len([event for event in events if event.type != "transcript"]),
            "drafts_total": drafts_total,
            "drafts_approved": drafts_approved,
            "open_alerts": open_alerts,
            "dismissed_alerts": dismissed_alerts,
            "tasks_total": len(tasks),
            "tasks_overdue": overdue,
            "documents_pending": pending_docs,
            "claim_gaps": (
                len(prep["missing_documents"])
                + len(prep["unbilled_procedures"])
                + len(prep.get("underbilled_items", []))
                + len(prep["unsupported_items"])
                + len(prep.get("contradictions", []))
            ),
            "llm_calls": len(llm_calls),
            "avg_latency_ms": avg_latency,
        },
        "illustrative": {
            "clinician_minutes_saved": int(drafts_approved) * 12,
            "revenue_at_risk": sum(
                item.get("amount", 0) for item in prep["billed_items"] if not item.get("documentation_event_ids")
            ),
            "leakage_identified": sum(
                1 for item in leak["findings"] if item["billing_status"] in {"unbilled", "underbilled"}
            ),
            "note": "Illustrative KPIs, not measured outcomes.",
        },
        "claim": {
            "status": prep["status"],
            "missing_documents": [item["label"] for item in prep["missing_documents"]],
            "total_amount": prep["total_amount"],
            "expected_total_amount": prep.get("expected_total_amount", prep["total_amount"]),
            "underbilled_items": prep.get("underbilled_items", []),
            "underbilled_amount": prep.get("underbilled_amount", 0),
            "contradictions": prep.get("contradictions", []),
        },
        "recent_audit": recent_audit,
    }


@router.get("/audit", dependencies=[Depends(identity.require("view_audit"))])
def audit_list(
    patient_id: str = "pat_ravi",
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    rows = list(
        db.scalars(
            select(AuditEntry)
            .where(AuditEntry.patient_id == patient_id)
            .order_by(AuditEntry.created_at.desc())
            .limit(limit)
        )
    )
    return {"audit": [_audit_dict(entry) for entry in rows], "count": len(rows)}


@router.get("/audit/verify", dependencies=[Depends(identity.require("view_audit"))])
def audit_verify(db: Session = Depends(get_db)):
    """Re-check the whole audit hash chain (audit_chain.verify_chain). Read-only; Admin only like the trail."""
    report = verify_chain(db)
    report.pop("hash_at_seq")
    return report


@router.get("/audit/checkpoint", dependencies=[Depends(identity.require("view_audit"))])
def audit_checkpoint(db: Session = Depends(get_db)):
    """A signed statement of the chain's head, to be kept somewhere other than this server. Needs
    AUDIT_CHECKPOINT_KEY; refuses (and says why) when the chain does not verify or has no chained entries."""
    try:
        return make_checkpoint(db)
    except UserFacingError as exc:
        raise HTTPException(409 if "chain" in str(exc).lower() else 503, str(exc))


@router.get("/audit/{entity_id}", dependencies=[Depends(identity.require("view_audit"))])
def audit_entity(entity_id: str, db: Session = Depends(get_db)):
    rows = list(
        db.scalars(
            select(AuditEntry).where(AuditEntry.entity_id == entity_id).order_by(AuditEntry.created_at.desc())
        )
    )
    return {"audit": [_audit_dict(entry) for entry in rows]}


# --------------------------------------------------------------------------
# Demo control
# --------------------------------------------------------------------------
@router.get("/demo/status", dependencies=[Depends(identity.require_browsable_patient)])
def demo_status(db: Session = Depends(get_db)):
    patient, encounter, state = _state(db)
    return {
        "patient": patient.name,
        "encounter": encounter.id,
        "events": len(list_events(db, patient.id, encounter.id, approved_only=True, device_limit=1000)),
        "mode": settings.effective_llm_mode,
        "demo_now": clock.now().replace(microsecond=0).isoformat(),
        "server_now": clock.real_utcnow().replace(microsecond=0).isoformat(),
    }


def is_production_tenant(db: Session) -> bool:
    """True when this deployment is production.

    Two independent checks: (1) the MEDIBYTES_ENV env var is "production"; (2) the tenant's row
    in the database is marked production. Either is enough to block demo reset.
    Only the clinical PostgreSQL schema has a tenants table; SQLite and plain-schema modes are
    never production via the DB check, but the env var check applies to all modes.
    """
    if settings.medibytes_env == "production":
        return True
    if not settings.clinical_pg_schema:
        return False
    environment = db.execute(
        text("SELECT environment FROM tenants WHERE id = :tenant_id"), {"tenant_id": settings.tenant_id}
    ).scalar()
    return environment == "production"


@router.post("/demo/reset", dependencies=[Depends(identity.require("reset_workspace")), Depends(auth.require_recent_password)])
def demo_reset(mode: Literal["start", "rehearsal"] = "rehearsal", db: Session = Depends(get_db)):
    # Reset deletes records and the audit trail: never on a real hospital's data.
    if is_production_tenant(db):
        raise HTTPException(403, "Demo reset is disabled for a production hospital")
    if not login_can_delete(db):
        raise HTTPException(403, "Demo reset needs the demo database login (with DELETE permission); this is the production login")
    # The demo reset is about the demo patient, whoever is open (clinical mode may have none: AZ-12).
    tokens = identity.set_context(identity.acting_user().id, identity.DEFAULT_PATIENT_ID)
    try:
        reset_demo(db, mode)
    finally:
        identity.reset_context(tokens)
    credits.reset(db)
    db.commit()
    return {"ok": True, "mode": mode}
