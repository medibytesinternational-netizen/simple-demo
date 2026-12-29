"""GET /api/my-work: the signed-in clinician's work across every patient, in one read.

Read only: nothing here writes, escalates or commits. Every part is included only when the role already holds the
permission for it, and each row carries the patient, ward and bed so a dashboard can open the right page. Tasks
follow the same viewing rule as the Tasks page (``visible_to_actor``); alerts say whether *this* user may
acknowledge them. "Today" is the hospital's calendar day (Asia/Kolkata wall time, as every stored time is).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Draft, Encounter, Patient
from . import tasks as task_engine
from .approval.f09_discharge import REQUIRED as DISCHARGE_REQUIRED
from .identity import can
from .timeline import _latest_labs, list_events, prefetched

PENDING_DRAFT = {"draft_ready", "human_edited", "model_unavailable"}
PENDING_REPORT = {"needs_confirmation", "pending", "needs_manual_entry"}
# The draft pages of the clinical modules; the discharge (F9) has its own part and the billing drafts (F12, F13) are the Admin's.
DRAFT_FEATURES = {"F1", "F2", "F3", "F4", "F6", "F7", "F10", "F11"}


def hospital_day(now: datetime) -> tuple[datetime, datetime]:
    """[start, end) of the hospital's calendar day containing ``now`` (naive hospital wall time)."""
    start = datetime.combine(now.date(), time.min)
    return start, start + timedelta(days=1)


def _place(patients: dict[str, dict]) -> dict[str, dict[str, Any]]:
    return {pid: {"patient_id": pid, "patient_name": row["name"], "mrn": row["mrn"], "ward": row["ward"], "bed": row["bed"]} for pid, row in patients.items()}


def my_work(db: Session) -> dict[str, Any]:
    now = utcnow()
    day_start, day_end = hospital_day(now)

    with prefetched(db):  # one set of hospital-wide reads, not a query per patient
        cache = db.info["prefetch"]
        everything = cache["all"]
        patients = list(db.scalars(select(Patient).order_by(Patient.name)))
        encounters = list(db.scalars(select(Encounter).order_by(Encounter.admitted_at.desc())))
        drafts = list(db.scalars(select(Draft).order_by(Draft.created_at.desc()))) if can("edit_draft") or can("discharge_draft") else []

        by_patient: dict[str, list[Encounter]] = {}
        for encounter in encounters:
            by_patient.setdefault(encounter.patient_id, []).append(encounter)

        def latest(patient_id: str) -> Encounter | None:
            mine = by_patient.get(patient_id, [])
            return next((e for e in mine if e.status == "active"), None) or max(mine, key=lambda e: e.discharged_at or e.admitted_at or datetime.min, default=None)

        info: dict[str, dict] = {}
        for patient in patients:
            encounter = latest(patient.id)
            info[patient.id] = {"name": patient.name, "mrn": patient.mrn, "ward": encounter.ward if encounter else None, "bed": encounter.bed if encounter else None,
                                "encounter": encounter}
        place = _place(info)  # only registered patients are listed: a row with no patient is never returned

        result: dict[str, Any] = {"as_of": now.isoformat(), "day_start": day_start.isoformat(), "day_end": day_end.isoformat()}

        # Tasks: the Tasks page's own rule, across every patient.
        open_tasks = [t for t in everything["tasks"] if t.status not in task_engine.CLOSED and t.patient_id in place and task_engine.visible_to_actor(t)]
        open_tasks.sort(key=task_engine.queue_key)
        result["tasks"] = [
            {
                "id": t.id, "title": t.title, "status": t.status, "priority": t.priority, "category": t.category or "general",
                "due_at": t.due_at.isoformat() if t.due_at else None,
                "is_overdue": bool(t.due_at and t.due_at < now),
                "escalation_level": t.escalation_level or 0,
                "assignee_role": t.assignee_role, "assigned_to": t.assigned_to,
                **place[t.patient_id],
            }
            for t in open_tasks
        ]

        # Alerts: every open alert, with whether this user may acknowledge it (a critical one needs a senior doctor).
        may_ack, may_ack_critical = can("acknowledge_alert"), can("acknowledge_critical_alert")
        result["alerts"] = [
            {
                "id": a.id, "severity": a.severity, "title": a.title, "rule_id": a.rule_id,
                "can_acknowledge": may_ack and (a.severity != "critical" or may_ack_critical),
                **place[a.patient_id],
            }
            for a in sorted(everything["alerts"], key=lambda a: (a.severity != "critical", a.created_at or datetime.min))
            if a.status == "open" and a.patient_id in place
        ]

        if can("edit_draft"):
            result["drafts"] = [
                {"id": d.id, "feature": d.feature, "status": d.status, **place[d.patient_id]}
                for d in drafts
                if d.feature in DRAFT_FEATURES and d.status in PENDING_DRAFT and d.patient_id in place
                and (d.feature != "F11" or can("refer"))  # referral drafts are worked by refer holders only
            ]

        if can("review_lab"):
            labs = []
            for patient_id, row in info.items():
                encounter = row["encounter"]
                if not encounter or encounter.status != "active":
                    continue
                for lab in _latest_labs(list_events(db, patient_id, encounter.id, approved_only=True, device_limit=1000)):
                    if lab.get("review_status") == "unreviewed":
                        labs.append({"event_id": lab["event_id"], "name": lab["name"], "value": lab["value"], "unit": lab["unit"], "flag": lab["flag"], **place[patient_id]})
            result["labs"] = labs

        if can("confirm_document"):
            result["reports"] = [
                {"id": d.id, "filename": d.filename, "ocr_status": d.ocr_status, **place[d.patient_id]}
                for d in everything["documents"]
                if d.ocr_status in PENDING_REPORT and d.patient_id in place
            ]

        if can("discharge_draft"):
            # An active stay whose required documentation (the discharge readiness rule) is complete and which has no discharge draft yet.
            have_draft = {d.patient_id for d in drafts if d.feature == "F9" and d.status in PENDING_DRAFT | {"approved"}}
            ready = []
            for patient_id, row in info.items():
                encounter = row["encounter"]
                if not encounter or encounter.status != "active" or patient_id in have_draft:
                    continue
                present = {e.type for e in list_events(db, patient_id, encounter.id, approved_only=True, device_limit=1000)}
                if all(key in present for key, _label, _source in DISCHARGE_REQUIRED):
                    ready.append(place[patient_id])
            result["discharges"] = ready

        if can("give_medicine"):
            # Doses recorded today, all patients (a nurse has no ward or patient assignment): given, held or refused.
            doses = 0
            for events in cache["events"].values():
                doses += sum(1 for e in events if e.type == "medication_administration" and e.created_at and day_start <= e.created_at < day_end)
            result["doses_today"] = doses
    return result
