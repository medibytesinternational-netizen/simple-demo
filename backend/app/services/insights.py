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

from ..db import utcnow
from ..integrations import outbox
from ..models import (
    Alert,
    AuditEntry,
    BillLineItem,
    CreditEntry,
    Document,
    Draft,
    Encounter,
    Patient,
    Task,
    TimelineEvent,
)
from ..models_ext.s17_integration import OutboundMessage
from . import credits, identity
from .approval.f09_discharge import discharge_readiness
from .drafts import FEATURE_EVENT_TYPES, FEATURE_TITLES, REVENUE_DRAFTS, may_act_on_draft
from .leakage import leakage
from .timeline import get_state

PERIOD_DAYS = {"today": 1, "7d": 7, "30d": 30}
DEFAULT_PERIOD = "7d"

# Green / amber / red limits per health indicator (lower values are better). None are approved yet
# (Decision D-9), so every indicator shows "Target not set". Add approved limits here only, e.g.
# "critical_alerts": {"green_max": 0, "amber_max": 2}.
THRESHOLDS: dict[str, dict[str, float]] = {}
HEALTH_INDICATORS = (
    "critical_alerts", "overdue_tasks", "analysis_to_review", "discharge_blockers", "revenue_at_risk", "hmis",
)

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
    prev_start: datetime
    prev_end: datetime
    days: tuple[date, ...]

    @property
    def shift(self) -> timedelta:
        return timedelta(days=PERIOD_DAYS[self.period])

    def as_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "previous_start": self.prev_start.isoformat(),
            "previous_end": self.prev_end.isoformat(),
            "days": [day.isoformat() for day in self.days],
        }


def window(period: str, now: datetime | None = None) -> Window:
    if period not in PERIOD_DAYS:
        raise ValueError(f"Period must be one of {', '.join(PERIOD_DAYS)}")
    now = now or utcnow()
    n = PERIOD_DAYS[period]
    start = datetime.combine(now.date() - timedelta(days=n - 1), time.min)
    shift = timedelta(days=n)
    return Window(period, start, now, start - shift, now - shift, tuple(start.date() + timedelta(days=i) for i in range(n)))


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


METRICS: tuple[Metric, ...] = (
    Metric("admissions", "Admissions (in)", "measured", _admissions),
    Metric("discharges", "Discharges (out)", "measured", _discharges),
    Metric("in_care", "In care now", "derived", lambda d: []),
    Metric("registrations", "New registrations", "measured", _registrations, no_ward=True),
    Metric("notes_signed", "Notes signed", "measured", _notes_signed),
    Metric("discharge_summaries", "Discharge summaries signed", "measured", _discharge_summaries),
    Metric("reports_received", "Scan/lab reports received", "measured", _reports_received),
    Metric("alerts_raised", "Alerts raised", "measured", _alerts_raised),
    Metric("alerts_resolved", "Alerts resolved", "measured", _alerts_resolved),
    Metric("tasks_created", "Tasks created", "measured", _tasks_created),
    Metric("tasks_completed", "Tasks completed", "measured", _tasks_completed),
    Metric("on_time_rate", "On-time task completion", "derived", _tasks_completed, unit="%", aggregate="rate"),
    Metric("escalations", "Escalations", "measured", _escalations),
    Metric("alert_resolution_hours", "Median alert resolution time", "derived", _alerts_resolved, unit="h", aggregate="median"),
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
    out: dict[str, Any] = {"key": metric.key, "label": metric.label, "basis": metric.basis, "unit": metric.unit}
    if metric.no_ward and (ward or visit):
        return {**out, "current": None, "previous": None, "change": None, "change_pct": None, "no_previous": False,
                "reason": "Registrations have no ward or visit type", "series": []}
    current = _value(d, metric, w.start, w.end, ward, visit)
    previous = _value(d, metric, w.prev_start, w.prev_end, ward, visit)
    out.update({"current": current, "previous": previous, **_change(current, previous)})
    if current is None:
        out["reason"] = "No records in this period to calculate from"
    if series:
        points = []
        for day in w.days:
            start, end = _day_bounds(day, w.end)
            prev_day = day - w.shift
            p_start, p_end = _day_bounds(prev_day, w.prev_end)
            points.append({
                "day": day.isoformat(),
                "current": _value(d, metric, start, end, ward, visit),
                "previous_day": prev_day.isoformat(),
                "previous": _value(d, metric, p_start, p_end, ward, visit),
            })
        out["series"] = points
    return out


def filter_options(d: Data) -> dict[str, list[str]]:
    return {
        "wards": sorted({e.ward for e in d.encounters if e.ward}),
        "visits": sorted({e.kind for e in d.encounters if e.kind}),
    }


# ---------------------------------------------------------------------------- right now
def _open_critical(d: Data) -> list[Item]:
    rows = [a for a in d.alerts if a.status == "open" and a.severity == "critical"]
    rows.sort(key=lambda a: a.created_at or datetime.max)  # open longest first
    return [_alert_item(a, a.created_at) for a in rows]


def _overdue(d: Data) -> list[Item]:
    rows = [t for t in d.tasks if t.status not in CLOSED_TASK and t.due_at and t.due_at < d.now]
    rows.sort(key=lambda t: t.due_at)
    out = []
    for t in rows:
        item = _task_item(t, t.due_at)
        item.detail = f"Overdue by {_hours(d.now - t.due_at)} h · escalation level {t.escalation_level or 0}"
        out.append(item)
    return out


def _to_review(d: Data) -> list[Item]:
    rows = [x for x in d.drafts if x.status in PENDING_DRAFT and x.feature not in REVENUE_DRAFTS]
    rows.sort(key=lambda x: x.created_at or datetime.max)
    return [Item(x.id, x.created_at, x.patient_id, x.encounter_id, FEATURE_TITLES.get(x.feature, x.feature),
                 x.status.replace("_", " "), x.edited_by or "", x.status, extra={"feature": x.feature}) for x in rows]


def _in_care_now(d: Data, at: datetime | None = None) -> list[Item]:
    at = at or d.now
    rows = sorted((e for e in d.encounters if _in_care_at(e, at)), key=lambda e: e.admitted_at)
    return [Item(e.id, e.admitted_at, e.patient_id, e.id, f"{e.kind} stay",
                 f"Day {(at.date() - e.admitted_at.date()).days + 1}", e.attending or "", e.status) for e in rows]


def _discharge_blockers(d: Data) -> list[Item]:
    """Stays whose discharge summary is started but not signed, and that the readiness check holds up."""
    started = {x.encounter_id for x in d.drafts if x.feature == "F9" and x.status in PENDING_DRAFT}
    out = []
    for e in d.encounters:
        patient = d.patients.get(e.patient_id)
        if e.status != "active" or e.id not in started or not patient:
            continue
        check = discharge_readiness(d.db, patient, e)
        missing = [item["label"] for item in check["items"] if not item["present"]]
        warnings = [f"{len(rows)} {key.replace('_', ' ')}" for key, rows in check["warnings"].items() if rows]
        if missing or warnings:
            detail = "; ".join(filter(None, [f"Missing: {', '.join(missing)}" if missing else "", ", ".join(warnings)]))
            out.append(Item(e.id, e.admitted_at, e.patient_id, e.id, "Discharge summary started", detail,
                            status="not ready" if missing else "needs a reason"))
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
            out.append(Item(e.id, e.admitted_at, e.patient_id, e.id, f"{result['count']} billing gaps",
                            f"₹{result['leakage_amount']:,.0f} not on the bill", value=result["leakage_amount"]))
    return out


def _hmis_messages(d: Data) -> list[Item]:
    rows = d.db.scalars(select(OutboundMessage).where(OutboundMessage.status.in_(("failed", "queued", "not_configured"))))
    return [Item(m.id, m.created_at, m.patient_id, None, m.resource_type, m.last_error or "", status=m.status,
                 extra={"attempts": m.attempts}) for m in rows]


def _health(key: str, value: float | None) -> str:
    if value is None:
        return "no_data"
    limits = THRESHOLDS.get(key)
    if not limits:
        return "not_set"
    if value <= limits["green_max"]:
        return "green"
    return "amber" if value <= limits["amber_max"] else "red"


def right_now(d: Data) -> dict[str, Any]:
    in_care = _in_care_now(d)
    by_ward: dict[str, int] = {}
    for item in in_care:
        ward = d.place(item).ward or "Unassigned"
        by_ward[ward] = by_ward.get(ward, 0) + 1
    overdue = _overdue(d)
    revenue = _revenue_at_risk(d)
    hmis = outbox.status(d.db)
    hmis_open = hmis["queued"] + hmis["failed"] + hmis["not_configured"]
    tiles = [
        {"key": "in_care", "label": "Patients in care", "value": len(in_care), "breakdown": by_ward},
        {"key": "critical_alerts", "label": "Critical alerts", "value": len(_open_critical(d))},
        {"key": "overdue_tasks", "label": "Overdue tasks", "value": len(overdue),
         "note": f"{sum(1 for t in d.tasks if t.status not in CLOSED_TASK and (t.escalation_level or 0) > 0)} escalated"},
        {"key": "analysis_to_review", "label": "MediBytes Analysis to review", "value": len(_to_review(d))},
        {"key": "discharge_blockers", "label": "Discharge blockers", "value": len(_discharge_blockers(d))},
        {"key": "revenue_at_risk", "label": "Revenue at risk", "value": round(sum(i.value or 0 for i in revenue), 2),
         "unit": "INR", "note": f"{len(revenue)} {'stay' if len(revenue) == 1 else 'stays'}", "label_note": "Demo bill data"},
        {"key": "hmis", "label": "HMIS link", "value": hmis_open if hmis["configured"] else None,
         "note": hmis["banner"], "reason": None if hmis["configured"] else "No hospital system is connected"},
    ]
    for tile in tiles:
        if tile["key"] in HEALTH_INDICATORS:
            tile["status"] = _health(tile["key"], tile["value"])
            tile["target"] = THRESHOLDS.get(tile["key"])
    statuses = [tile["status"] for tile in tiles if "status" in tile]
    health = {
        "indicators": len(statuses),
        "measured": sum(1 for s in statuses if s != "no_data"),
        **{s: statuses.count(s) for s in ("green", "amber", "red", "not_set", "no_data")},
        "targets_set": bool(THRESHOLDS),
    }
    return {"tiles": tiles, "health": health}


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
    "discharge_blockers": _discharge_blockers,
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
        raise ValueError(f"Unknown record list {kind}")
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
    return {
        "kind": kind,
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
