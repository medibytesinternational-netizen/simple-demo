"""Hospital insights for the Admin tabs (Dashboard, Hospital Activity, Doctors & Staff,
MediBytes Performance, Credits & Usage).

Read-only. Every figure is counted from existing records; nothing is estimated or filled in.
Stored times are naive hospital-local datetimes (see ``clock.now``), so a calendar day here is a
hospital day. A period is the last N hospital days up to now; the previous period is the same
window moved back N days, so both cover the same hours ("today so far" against "yesterday to the
same time").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import UserFacingError
from ..db import utcnow
from ..integrations import outbox
from ..models import (
    Alert,
    AuditEntry,
    BillLineItem,
    ClaimReview,
    CreditEntry,
    Document,
    Draft,
    Encounter,
    Patient,
    Task,
    TimelineEvent,
)
from ..models_ext.s17_integration import IntegrationSync, OutboundMessage
from . import credits, identity
from .approval.f09_discharge import discharge_readiness
from .drafts import FEATURE_EVENT_TYPES, FEATURE_TITLES, REVENUE_DRAFTS, may_act_on_draft
from .leakage import leakage
from .timeline import get_state

PERIOD_DAYS = {"today": 1, "7d": 7, "30d": 30}
ALL_TIME = "all"  # from the first record on; there is no previous period to compare with
DEFAULT_PERIOD = "7d"

# ---- Workflow-health targets: the one place to change them. ------------------------------------
# Green up to green_max, amber up to amber_max, red above (lower is better). These are PROVISIONAL
# starting values chosen by the product owner on 2026-12-14, awaiting hospital management approval
# (Decision D-9). An indicator left out here shows "Target not set".
THRESHOLDS: dict[str, dict[str, float]] = {
    "critical_alerts": {"green_max": 0, "amber_max": 2},
    "overdue_tasks": {"green_max": 0, "amber_max": 3},
    "analysis_to_review": {"green_max": 2, "amber_max": 5},
    "discharge_blockers": {"green_max": 0, "amber_max": 1},
}
THRESHOLDS_PROVISIONAL = True
TARGETS_NOTE = "Targets: provisional - awaiting management approval"
# The HMIS link is judged on its state, not a number. Not connected = No data.
HMIS_TARGET = {
    "green": "Connected, nothing failed",
    "amber": "Messages waiting or held",
    "red": "Last sync failed, or a message failed",
}
HEALTH_INDICATORS = (
    "critical_alerts", "overdue_tasks", "analysis_to_review", "discharge_blockers", "revenue_at_risk", "hmis",
)
# What each indicator counts, for "What is this?".
HEALTH_COUNTS = {
    "critical_alerts": "Critical safety alerts still open",
    "overdue_tasks": "Open tasks past their due time",
    "analysis_to_review": "MediBytes Analysis drafts waiting for a clinician to approve",
    "discharge_blockers": "Stays with a discharge summary started that the readiness check holds up",
    "revenue_at_risk": "Documented care not on the bill, in rupees (demo bill data)",
    "hmis": "Connection to the hospital system and messages not sent",
}

PENDING_DRAFT = {"draft_ready", "human_edited", "model_unavailable"}
CLOSED_TASK = {"completed", "cancelled"}
# Signed clinical documents: every note type a draft becomes, except the billing reviews, plus nursing notes.
NOTE_TYPES = {kind for feature, kind in FEATURE_EVENT_TYPES.items() if feature not in REVENUE_DRAFTS} | {"nursing_note"}
# The existing safety rules (services/rules.py), described as they are written there.
RULE_LABELS = {
    "R1": "Metformin ordered while eGFR is below 30",
    "R2": "Penicillin-class drug with a documented penicillin allergy",
    "R3": "Abnormal result nobody has reviewed",
    "R4": "Interacting medicines both active",
    "R5": "A note contradicts the recorded allergy state",
    "R6": "Plan to hold or stop a drug not matched by the order list",
}
# Allergy conflicts: the drug-against-allergy rule and the note-against-allergy-record rule.
CONTRADICTION_RULES = ("R2", "R5")
OPERATION_LABELS = {
    "report_reading": "Report reading",
    "report_analysis": "Report analysis",
    "voice_note": "Voice notes",
    "medicine_reconciliation": "Medicine reconciliation",
    "discharge_summary": "Discharge summaries",
}
FEATURE_LABELS = {**FEATURE_TITLES, "F8": "Inbound reports"}


# ---------------------------------------------------------------------------- periods
@dataclass(frozen=True)
class Window:
    period: str
    start: datetime
    end: datetime
    prev_start: datetime | None  # None for All time: nothing to compare with
    prev_end: datetime | None
    days: tuple[date, ...]

    @property
    def compare(self) -> bool:
        return self.prev_start is not None

    @property
    def shift(self) -> timedelta:
        return timedelta(days=PERIOD_DAYS[self.period])

    def as_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "previous_start": self.prev_start.isoformat() if self.prev_start else None,
            "previous_end": self.prev_end.isoformat() if self.prev_end else None,
            "days": [day.isoformat() for day in self.days],
        }


def window(period: str, now: datetime | None = None, first: date | None = None) -> Window:
    """``first`` is the first day with records, the start of All time."""
    if period not in PERIOD_DAYS and period != ALL_TIME:
        raise UserFacingError(f"Period must be one of {', '.join([*PERIOD_DAYS, ALL_TIME])}")
    now = now or utcnow()
    if period == ALL_TIME:
        # shortcut: one chart point per day; group by week if the history grows past a few hundred days.
        begin = min(first or now.date(), now.date())
        n = (now.date() - begin).days + 1
        return Window(period, datetime.combine(begin, time.min), now, None, None, tuple(begin + timedelta(days=i) for i in range(n)))
    n = PERIOD_DAYS[period]
    start = datetime.combine(now.date() - timedelta(days=n - 1), time.min)
    shift = timedelta(days=n)
    return Window(period, start, now, start - shift, now - shift, tuple(start.date() + timedelta(days=i) for i in range(n)))


def period_window(d: "Data", period: str) -> Window:
    return window(period, d.now, d.first_day() if period == ALL_TIME else None)


def _within(at: datetime | None, start: datetime, end: datetime) -> bool:
    return at is not None and start <= at <= end


def _day_bounds(day: date, end: datetime) -> tuple[datetime, datetime]:
    """One hospital day, cut at ``end`` so a day in progress stops at now."""
    start = datetime.combine(day, time.min)
    return start, min(start + timedelta(days=1) - timedelta(microseconds=1), end)


# ---------------------------------------------------------------------------- data
@dataclass
class Item:
    """One record behind a number."""

    id: str
    at: datetime | None
    patient_id: str | None
    encounter_id: str | None
    title: str
    detail: str = ""
    by: str = ""
    status: str = ""
    value: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Data:
    """Everything a request reads, loaded once. The hospital is small; the dashboard does the same."""

    def __init__(self, db: Session, now: datetime | None = None):
        self.db = db
        self.now = now or utcnow()
        self.patients = {p.id: p for p in db.scalars(select(Patient))}
        self.encounters = list(db.scalars(select(Encounter)))
        self.encounter_by_id = {e.id: e for e in self.encounters}
        self.alerts = list(db.scalars(select(Alert)))
        self.tasks = list(db.scalars(select(Task)))
        self.drafts = list(db.scalars(select(Draft)))
        self.documents = list(db.scalars(select(Document)))
        self._items: dict[str, list[Item]] = {}
        self.notes = list(
            db.scalars(select(TimelineEvent).where(TimelineEvent.type.in_(NOTE_TYPES), TimelineEvent.status == "approved"))
        )

    def first_day(self) -> date | None:
        times = [
            *(e.admitted_at for e in self.encounters), *(p.created_at for p in self.patients.values()),
            *(a.created_at for a in self.alerts), *(t.created_at for t in self.tasks), *(x.created_at for x in self.drafts),
            *(doc.uploaded_at for doc in self.documents), *(n.approved_at for n in self.notes),
        ]
        return min((t for t in times if t), default=self.now).date()

    def items(self, metric: "Metric") -> list[Item]:
        if metric.key not in self._items:
            self._items[metric.key] = metric.items(self)
        return self._items[metric.key]

    def current_encounter(self, patient_id: str | None) -> Encounter | None:
        mine = [e for e in self.encounters if e.patient_id == patient_id]
        active = [e for e in mine if e.status == "active"]
        if active:
            return max(active, key=lambda e: e.admitted_at or datetime.min)
        return max(mine, key=lambda e: e.discharged_at or e.admitted_at or datetime.min, default=None)

    def place(self, item: Item) -> Encounter | None:
        return self.encounter_by_id.get(item.encounter_id or "") or self.current_encounter(item.patient_id)

    def matches(self, item: Item, ward: str | None, visit: str | None) -> bool:
        if not ward and not visit:
            return True
        encounter = self.place(item)
        return bool(encounter) and (not ward or encounter.ward == ward) and (not visit or encounter.kind == visit)

    def record(self, item: Item) -> dict[str, Any]:
        patient = self.patients.get(item.patient_id or "")
        encounter = self.place(item)
        return {
            "id": item.id,
            "patient_id": item.patient_id,
            "patient_name": patient.name if patient else None,
            "mrn": patient.mrn if patient else None,
            "ward": encounter.ward if encounter else None,
            "bed": encounter.bed if encounter else None,
            "visit": encounter.kind if encounter else None,
            "browsable": identity.is_browsable(item.patient_id) if item.patient_id else False,
            "title": item.title,
            "detail": item.detail,
            "at": item.at.isoformat() if item.at else None,
            "by": item.by,
            "status": item.status,
            **item.extra,
        }


def _in_care_at(encounter: Encounter, at: datetime) -> bool:
    if not encounter.admitted_at or encounter.admitted_at > at:
        return False
    if encounter.discharged_at:
        return encounter.discharged_at > at
    return encounter.status == "active"


def _hours(delta: timedelta) -> float:
    return round(delta.total_seconds() / 3600, 1)


# ---------------------------------------------------------------------------- period metrics
def _admissions(d: Data) -> list[Item]:
    return [
        Item(e.id, e.admitted_at, e.patient_id, e.id, f"{e.kind} admission", e.ward or "", status=e.status)
        for e in d.encounters
        if (e.kind or "").upper() != "OPD" and e.admitted_at
    ]


def _discharges(d: Data) -> list[Item]:
    out = []
    for e in d.encounters:
        if e.status != "discharged" or not e.discharged_at:
            continue
        stay = f"Stay {(e.discharged_at - e.admitted_at).days} days" if e.admitted_at else "Admission time not recorded"
        out.append(Item(e.id, e.discharged_at, e.patient_id, e.id, f"{e.kind} discharge", stay, status=e.status,
                        extra={"admitted_at": e.admitted_at.isoformat() if e.admitted_at else None}))
    return out


def _registrations(d: Data) -> list[Item]:
    return [Item(p.id, p.created_at, p.id, None, "Registered", f"{p.age} {p.sex}") for p in d.patients.values()]


def _notes_signed(d: Data) -> list[Item]:
    return [Item(n.id, n.approved_at, n.patient_id, n.encounter_id, n.title, n.type.replace("_", " "), n.approved_by or "",
                 extra={"type": n.type}) for n in d.notes if n.approved_at]


def _discharge_summaries(d: Data) -> list[Item]:
    return [item for item in _notes_signed(d) if item.extra["type"] == "discharge_summary"]


def _reports_received(d: Data) -> list[Item]:
    return [Item(doc.id, doc.uploaded_at, doc.patient_id, doc.encounter_id, doc.filename or "Report",
                 (doc.doc_type or "").replace("_", " "), doc.uploaded_by or "", doc.ocr_status or "") for doc in d.documents]


def _alert_item(a: Alert, at: datetime | None) -> Item:
    return Item(a.id, at, a.patient_id, a.encounter_id, a.title, f"{a.rule_id} · {a.severity}", status=a.status,
                extra={"rule_id": a.rule_id, "category": a.dismissal_category})


def _alerts_raised(d: Data) -> list[Item]:
    return [_alert_item(a, a.created_at) for a in d.alerts]


def _critical_raised(d: Data) -> list[Item]:
    return [_alert_item(a, a.created_at) for a in d.alerts if a.severity == "critical"]


def _alerts_resolved(d: Data) -> list[Item]:
    out = []
    for a in d.alerts:
        if a.resolved_at:
            item = _alert_item(a, a.resolved_at)
            item.value = _hours(a.resolved_at - a.created_at) if a.created_at else None
            item.detail += f" · resolved in {item.value} h" if item.value is not None else ""
            out.append(item)
    return out


def _task_item(t: Task, at: datetime | None) -> Item:
    return Item(t.id, at, t.patient_id, t.encounter_id, t.title, t.priority or "", t.assigned_to or "", t.status)


def _tasks_created(d: Data) -> list[Item]:
    return [_task_item(t, t.created_at) for t in d.tasks]


def _tasks_completed(d: Data) -> list[Item]:
    out = []
    for t in d.tasks:
        if t.status == "completed" and t.completed_at:
            item = _task_item(t, t.completed_at)
            if t.due_at:
                item.value = 1.0 if t.completed_at <= t.due_at else 0.0
                item.detail = "On time" if item.value else "Late"
            else:
                item.detail = "No due time"
            out.append(item)
    return out


def _escalations(d: Data) -> list[Item]:
    return [Item(t.id, t.escalated_at, t.patient_id, t.encounter_id, t.title, t.escalation_reason or "",
                 t.assigned_to or "", f"level {t.escalation_level or 0}") for t in d.tasks if t.escalated_at]


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    basis: str  # "measured": a count of records; "derived": calculated from two or more fields
    items: Callable[[Data], list[Item]]
    unit: str = ""
    aggregate: str = "count"  # count | rate | median
    no_ward: bool = False  # the records carry no ward or visit type
    # Which way is an improvement, for the arrow colour: "up", "down", or "" when neither (volume of work).
    better: str = ""
    noun: str = "records"  # "4 discharges" in the chart tooltip


METRICS: tuple[Metric, ...] = (
    Metric("admissions", "Admissions (in)", "measured", _admissions, noun="admissions"),
    Metric("discharges", "Discharges (out)", "measured", _discharges, better="up", noun="discharges"),
    Metric("in_care", "In care now", "derived", lambda d: [], noun="patients"),
    Metric("registrations", "New registrations", "measured", _registrations, no_ward=True, noun="registrations"),
    Metric("notes_signed", "Notes signed", "measured", _notes_signed, better="up", noun="notes"),
    Metric("discharge_summaries", "Discharge summaries signed", "measured", _discharge_summaries, better="up", noun="summaries"),
    Metric("reports_received", "Scan/lab reports received", "measured", _reports_received, noun="reports"),
    Metric("alerts_raised", "Alerts raised", "measured", _alerts_raised, better="down", noun="alerts"),
    Metric("critical_alerts_raised", "Critical alerts raised", "measured", _critical_raised, better="down", noun="critical alerts"),
    Metric("alerts_resolved", "Alerts resolved", "measured", _alerts_resolved, better="up", noun="alerts"),
    Metric("tasks_created", "Tasks created", "measured", _tasks_created, noun="tasks"),
    Metric("tasks_completed", "Tasks completed", "measured", _tasks_completed, better="up", noun="tasks"),
    Metric("on_time_rate", "On-time task completion", "derived", _tasks_completed, unit="%", aggregate="rate", better="up"),
    Metric("escalations", "Escalations", "measured", _escalations, better="down", noun="escalations"),
    Metric("alert_resolution_hours", "Median alert resolution time", "derived", _alerts_resolved, unit="h", aggregate="median", better="down"),
)
METRIC_BY_KEY = {metric.key: metric for metric in METRICS}
CARD_METRICS = ("admissions", "discharges", "in_care", "registrations", "notes_signed", "discharge_summaries", "reports_received")


def _aggregate(metric: Metric, items: list[Item]) -> float | None:
    if metric.aggregate == "count":
        return len(items)
    values = [item.value for item in items if item.value is not None]
    if not values:
        return None
    if metric.aggregate == "rate":
        return round(100 * sum(values) / len(values), 1)
    return round(median(values), 1)


def _in_care_count(d: Data, at: datetime, ward: str | None, visit: str | None) -> int:
    return sum(
        1 for e in d.encounters
        if _in_care_at(e, at) and (not ward or e.ward == ward) and (not visit or e.kind == visit)
    )


def _value(d: Data, metric: Metric, start: datetime, end: datetime, ward: str | None, visit: str | None) -> float | None:
    if metric.key == "in_care":
        return _in_care_count(d, end, ward, visit)
    items = [i for i in d.items(metric) if _within(i.at, start, end) and d.matches(i, ward, visit)]
    return _aggregate(metric, items)


def _change(current: float | None, previous: float | None) -> dict[str, Any]:
    # Decision D-12 default: always the change in numbers; the percentage only when the previous value is above 0.
    if current is None or previous is None:
        return {"change": None, "change_pct": None, "no_previous": previous is None}
    change = round(current - previous, 1)
    pct = round(100 * change / previous) if previous else None
    return {"change": change, "change_pct": pct, "no_previous": previous == 0}


def metric_summary(d: Data, metric: Metric, w: Window, ward: str | None, visit: str | None, series: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"key": metric.key, "label": metric.label, "basis": metric.basis, "unit": metric.unit,
                           "better": metric.better, "noun": metric.noun, "compare": w.compare}
    if metric.no_ward and (ward or visit):
        return {**out, "current": None, "previous": None, "change": None, "change_pct": None, "no_previous": False,
                "not_ward_specific": True, "reason": "Registrations have no ward or visit type", "series": []}
    current = _value(d, metric, w.start, w.end, ward, visit)
    if w.compare:
        previous = _value(d, metric, w.prev_start, w.prev_end, ward, visit)
        out.update({"current": current, "previous": previous, **_change(current, previous)})
    else:
        out.update({"current": current, "previous": None, "change": None, "change_pct": None, "no_previous": False})
    if current is None:
        out["reason"] = "No records in this period to calculate from"
    if series:
        points = []
        for day in w.days:
            start, end = _day_bounds(day, w.end)
            point = {"day": day.isoformat(), "current": _value(d, metric, start, end, ward, visit), "previous_day": None, "previous": None}
            if w.compare:
                prev_day = day - w.shift
                p_start, p_end = _day_bounds(prev_day, w.prev_end)
                point.update({"previous_day": prev_day.isoformat(), "previous": _value(d, metric, p_start, p_end, ward, visit)})
            points.append(point)
        out["series"] = points
    return out


def filter_options(d: Data) -> dict[str, list[str]]:
    return {
        "wards": sorted({e.ward for e in d.encounters if e.ward}),
        "visits": sorted({e.kind for e in d.encounters if e.kind}),
    }


# ---------------------------------------------------------------------------- right now
def _age(start: datetime | None, now: datetime) -> str:
    """How long ago, in the largest unit that reads naturally: "35 min", "5 h", "2 days"."""
    if not start:
        return "—"
    minutes = max(0, int((now - start).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // 1440} days"


def _open_critical(d: Data) -> list[Item]:
    rows = [a for a in d.alerts if a.status == "open" and a.severity == "critical"]
    rows.sort(key=lambda a: a.created_at or datetime.max)  # open longest first
    out = []
    for a in rows:
        item = _alert_item(a, a.created_at)
        item.extra["open_for"] = _age(a.created_at, d.now)
        out.append(item)
    return out


def _overdue(d: Data) -> list[Item]:
    rows = [t for t in d.tasks if t.status not in CLOSED_TASK and t.due_at and t.due_at < d.now]
    rows.sort(key=lambda t: t.due_at)
    out = []
    for t in rows:
        item = _task_item(t, t.due_at)
        item.detail = f"Overdue by {_age(t.due_at, d.now)}"
        item.extra.update({"overdue_by": _age(t.due_at, d.now), "escalation_level": t.escalation_level or 0})
        out.append(item)
    return out


DRAFT_STATUS = {"draft_ready": "Ready", "human_edited": "Edited", "model_unavailable": "Model unavailable"}


def _to_review(d: Data) -> list[Item]:
    rows = [x for x in d.drafts if x.status in PENDING_DRAFT and x.feature not in REVENUE_DRAFTS]
    rows.sort(key=lambda x: x.created_at or datetime.max)
    return [Item(x.id, x.created_at, x.patient_id, x.encounter_id, FEATURE_TITLES.get(x.feature, x.feature),
                 DRAFT_STATUS.get(x.status, x.status), x.edited_by or "", x.status,
                 extra={"feature": x.feature, "age": _age(x.created_at, d.now)}) for x in rows]


def _in_care_now(d: Data, at: datetime | None = None) -> list[Item]:
    at = at or d.now
    rows = sorted((e for e in d.encounters if _in_care_at(e, at)), key=lambda e: e.admitted_at)
    out = []
    for e in rows:
        days = (at.date() - e.admitted_at.date()).days + 1
        out.append(Item(e.id, e.admitted_at, e.patient_id, e.id, f"{e.kind} stay", f"Day {days}", e.attending or "", e.status,
                        extra={"days_admitted": days}))
    return out


def _discharge_checks(d: Data) -> list[Item]:
    """Every active stay with a discharge summary started, blocked ones first; ``status`` says which."""
    started = {x.encounter_id for x in d.drafts if x.feature == "F9" and x.status in PENDING_DRAFT}
    out = []
    for e in d.encounters:
        patient = d.patients.get(e.patient_id)
        if e.status != "active" or e.id not in started or not patient:
            continue
        check = discharge_readiness(d.db, patient, e)
        missing = [item["label"] for item in check["items"] if not item["present"]]
        warnings = [f"{len(rows)} {key.replace('_', ' ')}" for key, rows in check["warnings"].items() if rows]
        status = "not ready" if missing else "needs a reason" if warnings else "ready"
        detail = "; ".join(filter(None, [f"Missing: {', '.join(missing)}" if missing else "", ", ".join(warnings)])) or "Ready"
        out.append(Item(e.id, e.admitted_at, e.patient_id, e.id, "Discharge summary started", detail, status=status,
                        extra={"missing": missing, "warnings": warnings, "ready": status == "ready"}))
    out.sort(key=lambda i: i.extra["ready"])
    return out


def _revenue_at_risk(d: Data) -> list[Item]:
    """Documented care the bill does not cover, per stay with a bill. Demo bill data, not a billing feed."""
    billed = {line.encounter_id for line in d.db.scalars(select(BillLineItem))}
    out = []
    for e in d.encounters:
        patient = d.patients.get(e.patient_id)
        if e.id not in billed or not patient:
            continue
        result = leakage(d.db, patient, e, get_state(d.db, patient, e))
        if result["leakage_amount"] > 0:
            gaps = [f for f in result["findings"] if f["billing_status"] in {"unbilled", "underbilled"} and f.get("variance")]
            top = max(gaps, key=lambda f: f["variance"], default=None)
            out.append(Item(e.id, e.admitted_at, e.patient_id, e.id, f"{result['count']} billing gaps",
                            f"₹{result['leakage_amount']:,.0f} not on the bill", value=result["leakage_amount"],
                            extra={"gap": result["leakage_amount"], "findings": result["count"],
                                   "top_item": top["procedure"] if top else None,
                                   "top_amount": round(top["variance"], 2) if top else None}))
    out.sort(key=lambda i: -(i.value or 0))
    return out


def _hmis_messages(d: Data) -> list[Item]:
    rows = d.db.scalars(select(OutboundMessage).where(OutboundMessage.status.in_(("failed", "queued", "not_configured"))))
    status = {"failed": "Failed", "queued": "Waiting", "not_configured": "Held, not sent"}
    return [Item(m.id, m.created_at, m.patient_id, None, m.resource_type, m.last_error or "", status=status.get(m.status, m.status),
                 extra={"attempts": m.attempts}) for m in rows]


def hmis_link(d: Data) -> dict[str, Any]:
    """The outbox status plus the last inbound exchange's counts, for the HMIS tile and drawer."""
    out = outbox.status(d.db)
    last = d.db.scalars(select(IntegrationSync).order_by(IntegrationSync.started_at.desc())).first()
    out["last_sync"] = {"created": last.created, "skipped": last.skipped, "errors": last.errors} if last else None
    last_at = parse_dt(out["last_sync_at"])
    out["last_sync_ago"] = f"{_age(last_at, d.now)} ago" if last_at else None
    return out


def parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _health(key: str, value: float | None) -> str:
    if value is None:
        return "no_data"
    limits = THRESHOLDS.get(key)
    if not limits:
        return "not_set"
    if value <= limits["green_max"]:
        return "green"
    return "amber" if value <= limits["amber_max"] else "red"


def _hmis_health(link: dict[str, Any]) -> str:
    if not link["configured"]:
        return "no_data"
    if link["last_sync_status"] == "failed" or link["failed"]:
        return "red"
    return "amber" if link["queued"] or link["not_configured"] else "green"


def _span(low: int, high: int) -> str:
    return str(low) if low == high else f"{low}–{high}"


def target(key: str) -> dict[str, str] | None:
    """The target in words, for the tile and "What is this?"; None when no target is set."""
    if key == "hmis":
        return HMIS_TARGET
    limits = THRESHOLDS.get(key)
    if not limits:
        return None
    green, amber = int(limits["green_max"]), int(limits["amber_max"])
    return {"green": _span(0, green), "amber": _span(green + 1, amber), "red": f"{amber + 1} or more"}


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def right_now(d: Data) -> dict[str, Any]:
    in_care = _in_care_now(d)
    by_ward = {ward: 0 for ward in filter_options(d)["wards"]}  # every known ward, empty ones included
    for item in in_care:
        ward = d.place(item).ward or "Unassigned"
        by_ward[ward] = by_ward.get(ward, 0) + 1
    critical = _open_critical(d)
    open_alerts = sum(1 for a in d.alerts if a.status == "open")
    overdue = _overdue(d)
    review = _to_review(d)
    checks = _discharge_checks(d)
    blocked = [i for i in checks if not i.extra["ready"]]
    missing = [label for i in blocked for label in i.extra["missing"]]
    top_missing = max(set(missing), key=missing.count) if missing else None
    revenue = _revenue_at_risk(d)
    link = hmis_link(d)
    if not link["configured"]:
        hmis_display, hmis_note = "Not connected", None
    elif link["last_sync_status"] == "failed":
        hmis_display = "Sync failed"
    else:
        hmis_display = "Connected"
    if link["configured"]:
        hmis_note = " · ".join(filter(None, [
            f"last sync {link['last_sync_ago']}" if link["last_sync_ago"] else "never synced",
            f"{link['failed']} failed" if link["failed"] else "",
            f"{link['queued']} waiting" if link["queued"] else "",
            f"{link['not_configured']} held" if link["not_configured"] else "",
        ]))
    tiles = [
        {"key": "in_care", "label": "Patients in care", "value": len(in_care), "breakdown": by_ward,
         "note": "now · count only", "basis": "measured"},
        {"key": "critical_alerts", "label": "Critical alerts", "value": len(critical), "basis": "measured",
         "note": f"{_plural(open_alerts, 'alert')} open" + (f" · oldest {critical[0].extra['open_for']}" if critical else "")},
        {"key": "overdue_tasks", "label": "Overdue tasks", "value": len(overdue), "basis": "measured",
         "note": f"{sum(1 for i in overdue if i.extra['escalation_level'] > 0)} escalated"},
        {"key": "analysis_to_review", "label": "MediBytes Analysis to review", "value": len(review), "basis": "measured",
         "note": f"oldest {review[0].extra['age']}" if review else "nothing waiting"},
        {"key": "discharge_blockers", "label": "Discharge blockers", "value": len(blocked), "basis": "derived",
         "note": f"{len(blocked)} of {_plural(len(checks), 'stay')} with a summary started"
                 + (f" · missing {top_missing.lower()}" if top_missing else "")},
        {"key": "revenue_at_risk", "label": "Revenue at risk", "value": round(sum(i.value or 0 for i in revenue), 2),
         "unit": "INR", "basis": "derived", "label_note": "Demo bill data",
         "note": f"{_plural(sum(i.extra['findings'] for i in revenue), 'finding')} · {_plural(len(revenue), 'stay')}"},
        {"key": "hmis", "label": "HMIS link", "basis": "measured", "display": hmis_display,
         "value": link["queued"] + link["failed"] + link["not_configured"] if link["configured"] else None,
         "note": hmis_note, "reason": None if link["configured"] else "No hospital system is connected"},
    ]
    for tile in tiles:
        if tile["key"] in HEALTH_INDICATORS:
            tile["status"] = _hmis_health(link) if tile["key"] == "hmis" else _health(tile["key"], tile["value"])
            tile["target"] = target(tile["key"])
            tile["counts"] = HEALTH_COUNTS[tile["key"]]
    statuses = [tile["status"] for tile in tiles if "status" in tile]
    health = {
        "indicators": len(statuses),
        "measured": sum(1 for s in statuses if s != "no_data"),
        **{s: statuses.count(s) for s in ("green", "amber", "red", "not_set", "no_data")},
        "targets_set": bool(THRESHOLDS),
        "provisional": THRESHOLDS_PROVISIONAL,
        "targets_note": TARGETS_NOTE if THRESHOLDS_PROVISIONAL else None,
    }
    return {"tiles": tiles, "health": health}


def health(d: Data) -> dict[str, Any]:
    """Feature 3: the six indicators with value, status, reason and target, and the headline counts."""
    now = right_now(d)
    return {"health": now["health"], "indicators": [tile for tile in now["tiles"] if "status" in tile]}


# ---------------------------------------------------------------------------- performance
def _audit(d: Data, *actions: str) -> list[AuditEntry]:
    return list(d.db.scalars(select(AuditEntry).where(AuditEntry.action.in_(actions))))


def _document_of(d: Data, entry: AuditEntry) -> Document | None:
    return next((doc for doc in d.documents if doc.id == entry.entity_id), None)


def _value_item(d: Data, entry: AuditEntry) -> Item:
    doc = _document_of(d, entry)
    after = entry.after or {}
    before = entry.before or {}
    detail = f"{after.get('field')}: {after.get('value')}"
    if "value" in before and before.get("value") != after.get("value"):
        detail = f"{after.get('field')}: {before.get('value')} → {after.get('value')}"
    return Item(entry.id, entry.created_at, entry.patient_id, doc.encounter_id if doc else None,
                doc.filename if doc else "Report", detail, entry.actor_name or "")


def _values_confirmed(d: Data) -> list[Item]:
    return [_value_item(d, e) for e in _audit(d, "document_field_confirmed")]


def _values_typed(d: Data) -> list[Item]:
    return [_value_item(d, e) for e in _audit(d, "document_field_entered")]


def _corrections(d: Data) -> tuple[list[Item], datetime | None]:
    """Values a person changed when confirming. Only entries that kept the old value can be counted."""
    kept = [e for e in _audit(d, "document_field_confirmed") if "value" in (e.before or {})]
    since = min((e.created_at for e in kept), default=None)
    changed = [_value_item(d, e) for e in kept if (e.before or {}).get("value") != (e.after or {}).get("value")]
    return changed, since


def _draft_item(x: Draft) -> Item:
    return Item(x.id, x.created_at, x.patient_id, x.encounter_id, FEATURE_TITLES.get(x.feature, x.feature),
                x.status.replace("_", " "), x.edited_by or x.approved_by or "", x.status, extra={"feature": x.feature})


def _generated(d: Data) -> list[Item]:
    return [_draft_item(x) for x in d.drafts if x.feature not in REVENUE_DRAFTS]


def _approved_unchanged(d: Data) -> list[Item]:
    return [_draft_item(x) for x in d.drafts if x.feature not in REVENUE_DRAFTS and x.status == "approved" and not x.edited_by]


def _edited(d: Data) -> list[Item]:
    return [_draft_item(x) for x in d.drafts if x.feature not in REVENUE_DRAFTS and x.edited_by]


def _rejected(d: Data) -> list[Item]:
    return [_draft_item(x) for x in d.drafts if x.feature not in REVENUE_DRAFTS and x.status == "rejected"]


def _rule_filter(rule: str | None) -> Callable[[Item], bool]:
    return lambda item: not rule or item.extra.get("rule_id") == rule


def _dismissed(d: Data) -> list[Item]:
    return [_alert_item(a, a.created_at) for a in d.alerts if a.status == "dismissed"]


def _false_positive(d: Data) -> list[Item]:
    return [_alert_item(a, a.created_at) for a in d.alerts if a.dismissal_category == "false_positive"]


def _contradictions(d: Data) -> list[Item]:
    return [_alert_item(a, a.created_at) for a in d.alerts if a.rule_id in CONTRADICTION_RULES]


def _in_period(d: Data, items: list[Item], w: Window, ward: str | None, visit: str | None) -> list[Item]:
    return [i for i in items if _within(i.at, w.start, w.end) and d.matches(i, ward, visit)]


def _rate(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def performance(d: Data, w: Window, ward: str | None, visit: str | None) -> dict[str, Any]:
    pick = lambda items: _in_period(d, items, w, ward, visit)  # noqa: E731
    generated, unchanged, edited, rejected = pick(_generated(d)), pick(_approved_unchanged(d)), pick(_edited(d)), pick(_rejected(d))
    approved = [i for i in generated if i.status == "approved"]
    decided = len(approved) + len(rejected)
    by_feature: dict[str, dict[str, Any]] = {}
    for item in generated:
        row = by_feature.setdefault(item.extra["feature"], {"feature": item.extra["feature"], "label": item.title,
                                                            "generated": 0, "approved_unchanged": 0, "edited": 0, "rejected": 0})
        row["generated"] += 1
    for key, items in (("approved_unchanged", unchanged), ("edited", edited), ("rejected", rejected)):
        for item in items:
            by_feature[item.extra["feature"]][key] += 1

    corrected, since = _corrections(d)
    confirmed = pick(_values_confirmed(d))
    corrected = pick(corrected)
    raised, dismissed, false_positive = pick(_alerts_raised(d)), pick(_dismissed(d)), pick(_false_positive(d))
    rules = []
    for rule_id, label in RULE_LABELS.items():
        mine = lambda items: [i for i in items if i.extra.get("rule_id") == rule_id]  # noqa: E731
        # As the Alert quality table: false positives against every dismissal given a category.
        categorised = sum(1 for i in mine(dismissed) if i.extra.get("category") in {"false_positive", "known_and_accepted", "acted_on"})
        rules.append({
            "rule_id": rule_id, "label": label, "raised": len(mine(raised)), "dismissed": len(mine(dismissed)),
            "false_positive": len(mine(false_positive)), "false_positive_rate": _rate(len(mine(false_positive)), categorised),
        })
    return {
        "notes": {
            "generated": len(generated), "approved_unchanged": len(unchanged), "edited": len(edited), "rejected": len(rejected),
            "pending": sum(1 for i in generated if i.status in PENDING_DRAFT),
            "approval_rate": _rate(len(unchanged), decided), "correction_rate": _rate(len(edited), len(generated)),
            "by_feature": sorted(by_feature.values(), key=lambda row: row["feature"]),
        },
        "documents": {
            "read": len(pick(_reports_received(d))),
            "values_confirmed": len(confirmed),
            "values_typed": len(pick(_values_typed(d))),
            "values_corrected": len(corrected) if since else None,
            "corrections_counted_from": since.isoformat() if since else None,
            "corrections_reason": None if since else "Counting starts with the next value a person confirms",
        },
        "safety": {
            "rules": rules,
            "contradictions": len([i for i in raised if i.extra.get("rule_id") in CONTRADICTION_RULES]),
            "contradiction_rules": [{"rule_id": r, "label": RULE_LABELS[r]} for r in CONTRADICTION_RULES],
        },
    }


# ---------------------------------------------------------------------------- record lists
RIGHT_NOW_KINDS: dict[str, Callable[[Data], list[Item]]] = {
    "critical_alerts": _open_critical,
    "overdue_tasks": _overdue,
    "analysis_to_review": _to_review,
    "discharge_blockers": _discharge_checks,  # the drawer lists ready stays too, after the blocked ones
    "revenue_at_risk": _revenue_at_risk,
    "hmis": _hmis_messages,
}
PERFORMANCE_KINDS: dict[str, Callable[[Data], list[Item]]] = {
    "drafts_generated": _generated,
    "drafts_approved_unchanged": _approved_unchanged,
    "drafts_edited": _edited,
    "drafts_rejected": _rejected,
    "values_confirmed": _values_confirmed,
    "values_typed": _values_typed,
    "values_corrected": lambda d: _corrections(d)[0],
    "alerts_dismissed": _dismissed,
    "alerts_false_positive": _false_positive,
    "contradictions": _contradictions,
}
RECORD_KINDS = ("in_care", *RIGHT_NOW_KINDS, *(m.key for m in METRICS if m.key != "in_care"), *PERFORMANCE_KINDS)


def records(
    d: Data, kind: str, w: Window, ward: str | None, visit: str | None, day: date | None,
    rule: str | None, offset: int, limit: int,
) -> dict[str, Any]:
    if kind not in RECORD_KINDS:
        raise UserFacingError(f"Unknown record list {kind}")
    if day:
        start, end = _day_bounds(day, d.now)
    else:
        start, end = w.start, w.end
    if kind == "in_care":
        items = _in_care_now(d, end if day else None)
    elif kind in RIGHT_NOW_KINDS:
        items = RIGHT_NOW_KINDS[kind](d)  # current state: the period does not apply
    else:
        source = METRIC_BY_KEY[kind].items if kind in METRIC_BY_KEY else PERFORMANCE_KINDS[kind]
        items = [i for i in source(d) if _within(i.at, start, end)]
        items.sort(key=lambda i: i.at, reverse=True)
    items = [i for i in items if d.matches(i, ward, visit) and _rule_filter(rule)(i)]
    page = items[offset: offset + limit]
    summary: dict[str, Any] | None = None
    if kind == "discharge_blockers":
        summary = {"blocked": sum(1 for i in items if not i.extra["ready"]), "started": len(items)}
    elif kind == "revenue_at_risk":
        summary = {"amount": round(sum(i.value or 0 for i in items), 2), "findings": sum(i.extra["findings"] for i in items),
                   "stays": len(items)}
    elif kind == "hmis":
        summary = hmis_link(d)
    return {
        "kind": kind,
        "summary": summary,
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < len(items) else None,
        "records": [d.record(i) for i in page],
    }


# ---------------------------------------------------------------------------- staff
def staff() -> list[identity.User]:
    return [user for user in identity.USERS if user.role in identity.TASK_ROLES]


def _links(d: Data) -> dict[str, dict[str, set[str]]]:
    """name -> patient id -> why: an open task, or a note written, edited or signed in the current stay."""
    stays = {e.id: e for e in d.encounters if e.status == "active"}
    links: dict[str, dict[str, set[str]]] = {}

    def add(name: str | None, patient_id: str, why: str) -> None:
        if name:
            links.setdefault(name, {}).setdefault(patient_id, set()).add(why)

    for t in d.tasks:
        stay = stays.get(t.encounter_id or "") or d.current_encounter(t.patient_id)
        if t.status not in CLOSED_TASK and stay and stay.status == "active":
            add(t.assigned_to, t.patient_id, "open task")
    for n in d.notes:
        if n.encounter_id in stays:
            add(n.author_name, n.patient_id, "note written")
            add(n.approved_by, n.patient_id, "note signed")
    for x in d.drafts:
        if x.encounter_id in stays and x.feature not in REVENUE_DRAFTS:
            add(x.edited_by, x.patient_id, "note edited")
            add(x.approved_by, x.patient_id, "note signed")
    drafts = {x.id: x for x in d.drafts}
    for entry in _audit(d, "draft_created"):
        x = drafts.get(entry.entity_id or "")
        if x and x.encounter_id in stays and x.feature not in REVENUE_DRAFTS:
            add(entry.actor_name, x.patient_id, "note written")
    return links


def _awaiting(d: Data, user: identity.User) -> list[Item]:
    """Pending drafts this person may sign, checked with the same rule the approve route uses."""
    out = []
    for x in d.drafts:
        if x.status not in PENDING_DRAFT or x.feature in REVENUE_DRAFTS:
            continue
        tokens = identity.set_context(user.id, x.patient_id)
        try:
            allowed = may_act_on_draft(x, "approve")
        finally:
            identity.reset_context(tokens)
        if allowed:
            out.append(_draft_item(x))
    return out


def doctors(d: Data, w: Window, user_id: str | None) -> dict[str, Any]:
    links = _links(d)
    open_tasks = [t for t in d.tasks if t.status not in CLOSED_TASK]
    people = []
    for user in staff():
        people.append({
            "id": user.id, "name": user.name, "role": user.role, "role_label": identity.ROLE_LABELS.get(user.role, user.role),
            "current_patients": len(links.get(user.name, {})),
            "patient_ids": sorted(links.get(user.name, {})),
            "open_tasks": sum(1 for t in open_tasks if t.assigned_to == user.name),
        })
    out: dict[str, Any] = {"staff": people, "link_note": "Patients they're working on (from tasks and notes)"}
    if user_id:
        user = next((u for u in staff() if u.id == user_id), None)
        if not user:
            raise LookupError("No such doctor or nurse")
        mine = links.get(user.name, {})
        patients = [Item(pid, None, pid, None, ", ".join(sorted(why))) for pid, why in sorted(mine.items())]
        tasks = sorted((_task_item(t, t.due_at) for t in open_tasks if t.assigned_to == user.name),
                       key=lambda i: i.at or datetime.max)
        signed = sorted((i for i in _notes_signed(d) if i.by == user.name and _within(i.at, w.start, w.end)),
                        key=lambda i: i.at, reverse=True)
        out["person"] = {
            "id": user.id, "name": user.name, "role_label": identity.ROLE_LABELS.get(user.role, user.role),
            "patients": [d.record(i) for i in patients],
            "open_tasks": [d.record(i) for i in tasks],
            "awaiting_approval": [d.record(i) for i in _awaiting(d, user)],
            "notes_signed": [d.record(i) for i in signed],
        }
    return out


# ---------------------------------------------------------------------------- claims
DEDUCTIONS_REASON = ("Not recorded: the app keeps no insurer settlement or deduction amounts, "
                     "so revenue lost to claim deductions cannot be counted.")


def claims(d: Data, w: Window) -> dict[str, Any]:
    """Claim review packs prepared per day (claim_reviews). Deductions have no source data, so they stay None."""
    times = [r.prepared_at or r.created_at for r in d.db.scalars(select(ClaimReview))]

    def count(start: datetime, end: datetime) -> int:
        return sum(1 for at in times if _within(at, start, end))

    series = []
    for day in w.days:
        start, end = _day_bounds(day, w.end)
        prev_day = day - w.shift
        p_start, p_end = _day_bounds(prev_day, w.prev_end)
        series.append({"day": day.isoformat(), "current": count(start, end), "previous_day": prev_day.isoformat(),
                       "previous": count(p_start, p_end)})
    current, previous = count(w.start, w.end), count(w.prev_start, w.prev_end)
    return {"claims": current, "claims_previous": previous, **_change(current, previous), "series": series,
            "deductions": None, "deductions_reason": DEDUCTIONS_REASON}


# ---------------------------------------------------------------------------- credits
def credit_usage(d: Data, w: Window) -> dict[str, Any]:
    account = credits.status(d.db, recent=0)
    entries = list(d.db.scalars(select(CreditEntry).order_by(CreditEntry.created_at.desc())))
    current = [e for e in entries if _within(e.created_at, w.start, w.end)]
    usage: dict[str, dict[str, Any]] = {}
    for e in current:
        row = usage.setdefault(e.operation, {
            "operation": e.operation, "label": OPERATION_LABELS.get(e.operation, e.operation),
            "feature": e.feature, "feature_label": FEATURE_LABELS.get(e.feature or "", e.feature or ""),
            "count": 0, "credits": 0,
        })
        row["count"] += 1
        row["credits"] += e.units

    def spent(start: datetime, end: datetime) -> int:
        return sum(e.units for e in entries if _within(e.created_at, start, end))

    series = []
    for day in w.days:
        start, end = _day_bounds(day, w.end)
        prev_day = day - w.shift
        p_start, p_end = _day_bounds(prev_day, w.prev_end)
        series.append({"day": day.isoformat(), "current": spent(start, end), "previous_day": prev_day.isoformat(),
                       "previous": spent(p_start, p_end)})
    used, used_before = spent(w.start, w.end), spent(w.prev_start, w.prev_end)
    return {
        "balance": account["balance"],
        "pack_size": account["pack_size"],
        "used_total": account["used"],
        "bought_total": account["pack_size"] - credits.DEFAULT_PACK,
        "packs": account["packs"],
        "schedule": [{"operation": k, "label": OPERATION_LABELS.get(k, k), "credits": v} for k, v in account["schedule"].items()],
        "used": used,
        "used_previous": used_before,
        **_change(used, used_before),
        "by_operation": sorted(usage.values(), key=lambda row: -row["credits"]),
        "series": series,
        "history": [
            {"id": e.id, "at": e.created_at.isoformat(), "operation": OPERATION_LABELS.get(e.operation, e.operation),
             "feature": FEATURE_LABELS.get(e.feature or "", e.feature or ""), "credits": e.units, "balance_after": e.balance_after,
             "by": e.actor or "", "patient_name": d.patients[e.patient_id].name if e.patient_id in d.patients else None}
            for e in current[:200]
        ],
        "history_since": entries[-1].created_at.isoformat() if entries else None,
        "notes": [
            "Only these operations use credits: report reading and analysis, voice notes, medicine reconciliation "
            "and discharge summaries. Note drafts and claim reviews do not.",
            "Pack purchases are not recorded one by one: only the total bought is known.",
            "A workspace reset clears the usage history.",
        ],
    }
