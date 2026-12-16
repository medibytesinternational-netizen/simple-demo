"""Read-only hospital insights for the Admin tabs. Every route needs ``view_insights`` (Admin only)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..services import insights
from ..services.timeline import prefetched
from ..services.identity import require

router = APIRouter(prefix="/insights", dependencies=[Depends(require("view_insights"))])

Period = Literal["today", "7d", "30d"]
# Hospital Activity and MediBytes Performance also offer All time (no previous period).
AnyPeriod = Literal["today", "7d", "30d", "all"]


def _clean(value: str | None) -> str | None:
    return value.strip() or None if value else None


@router.get("/overview")
def overview(period: AnyPeriod = insights.DEFAULT_PERIOD, ward: str | None = None, visit: str | None = None,
             db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    ward, visit = _clean(ward), _clean(visit)
    with prefetched(db):  # the per-patient billing-gap check reads each stay's events: load them once
        return {
            "as_of": d.now.isoformat(),
            "window": w.as_dict(),
            "filters": insights.filter_options(d),
            **insights.right_now(d),
            "cards": [insights.metric_summary(d, insights.METRIC_BY_KEY[key], w, ward, visit) for key in insights.CARD_METRICS],
        }


@router.get("/comparison")
def comparison(period: AnyPeriod = insights.DEFAULT_PERIOD, ward: str | None = None, visit: str | None = None,
               db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    ward, visit = _clean(ward), _clean(visit)
    wards = []
    for name in insights.filter_options(d)["wards"]:
        row = {"ward": name}
        for key in ("admissions", "discharges", "critical_alerts_raised", "on_time_rate", "in_care"):
            row[key] = insights.metric_summary(d, insights.METRIC_BY_KEY[key], w, name, visit)["current"]
        wards.append(row)
    return {
        "as_of": d.now.isoformat(),
        "window": w.as_dict(),
        "metrics": [insights.metric_summary(d, metric, w, ward, visit, series=True) for metric in insights.METRICS],
        "wards": wards,
        # Beds in use per ward now; capacity is the frontend's configured bed list.
        "occupancy": {name: insights._in_care_count(d, d.now, name, None) for name in insights.filter_options(d)["wards"]},
    }


@router.get("/health")
def health(db: Session = Depends(get_db)):
    d = insights.Data(db)
    return {"as_of": d.now.isoformat(), **insights.health(d)}


@router.get("/records")
def records(
    kind: str,
    period: AnyPeriod = insights.DEFAULT_PERIOD,
    ward: str | None = None,
    visit: str | None = None,
    day: date | None = None,
    rule: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    if kind not in insights.RECORD_KINDS:
        raise HTTPException(400, f"Unknown record list: {kind}")
    d = insights.Data(db)
    w = insights.period_window(d, period)
    return insights.records(d, kind, w, _clean(ward), _clean(visit), day, _clean(rule), offset, limit)


@router.get("/doctors")
def doctors(period: Period = insights.DEFAULT_PERIOD, user_id: str | None = None, db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    try:
        return {"as_of": d.now.isoformat(), "window": w.as_dict(), **insights.doctors(d, w, _clean(user_id))}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/performance")
def performance(period: AnyPeriod = insights.DEFAULT_PERIOD, ward: str | None = None, visit: str | None = None,
                db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    return {"as_of": d.now.isoformat(), "window": w.as_dict(), "filters": insights.filter_options(d),
            **insights.performance(d, w, _clean(ward), _clean(visit))}


@router.get("/credits")
def credit_usage(period: Period = insights.DEFAULT_PERIOD, db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    return {"as_of": d.now.isoformat(), "window": w.as_dict(), **insights.credit_usage(d, w)}


@router.get("/claims")
def claim_counts(period: Period = insights.DEFAULT_PERIOD, db: Session = Depends(get_db)):
    d = insights.Data(db)
    w = insights.period_window(d, period)
    return {"as_of": d.now.isoformat(), "window": w.as_dict(), **insights.claims(d, w)}
