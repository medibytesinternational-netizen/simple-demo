"""Admin insights (/api/insights/*): permission, period boundaries, previous-period alignment, ward
filter, empty periods, record lists, staff workload, MediBytes performance and credit usage.

The demo data is from October, so these tests write their own records with known dates, relative
to the test clock, in two wards no seed uses ("Ward T", "Ward U"). Every figure checked is non-zero
unless the test is about an empty period.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from app.db import SessionLocal, utcnow
from app.models import Alert, AuditEntry, ClaimReview, CreditEntry, Document, Draft, Encounter, Patient, Task, TimelineEvent
from app.models_ext.s17_integration import IntegrationSync, OutboundMessage
from app.services import insights

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

ENDPOINTS = ["overview", "comparison", "records?kind=admissions", "doctors", "performance", "credits", "health", "claims"]
T, U = "Ward T", "Ward U"
KIRAN, ARJUN = "Dr. Kiran Patel", "Dr. Arjun Rao"


def _get(client, path: str, **params):
    response = client.get(f"/api/insights/{path}", params=params, headers=user(ADMIN))
    assert response.status_code == 200, response.text
    return response.json()


def _metric(body: dict, key: str) -> dict:
    return next(row for row in body["metrics" if "metrics" in body else "cards"] if row["key"] == key)


@pytest.mark.parametrize("path", ENDPOINTS)
def test_every_insights_endpoint_is_for_the_admin_only(fresh, path):
    assert fresh.get(f"/api/insights/{path}", headers=user(ADMIN)).status_code == 200
    for staff in (SENIOR, JUNIOR, NURSE):
        assert fresh.get(f"/api/insights/{path}", headers=user(staff)).status_code == 403, staff


def test_view_insights_is_held_by_the_admin_only(fresh):
    for staff, expected in ((ADMIN, True), (SENIOR, False), (JUNIOR, False), (NURSE, False)):
        actions = fresh.get("/api/meta", headers=user(staff)).json()["allowed_actions"]
        assert ("view_insights" in actions) is expected, staff


def test_a_period_is_the_last_n_hospital_days_and_the_previous_one_the_same_hours_before():
    now = datetime(2026, 12, 14, 10, 30)
    today = insights.window("today", now)
    assert (today.start, today.end) == (datetime(2026, 12, 14), now)
    assert (today.prev_start, today.prev_end) == (datetime(2026, 12, 13), datetime(2026, 12, 13, 10, 30))
    week = insights.window("7d", now)
    assert week.start == datetime(2026, 12, 8) and len(week.days) == 7 and week.days[-1].isoformat() == "2026-12-14"
    assert (week.prev_start, week.prev_end) == (datetime(2026, 12, 1), datetime(2026, 12, 7, 10, 30))
    month = insights.window("30d", now)
    assert month.start == datetime(2026, 11, 15) and month.prev_start == datetime(2026, 10, 16)
    with pytest.raises(ValueError):
        insights.window("year", now)


# --------------------------------------------------------------------------- fixture data
@pytest.fixture()
def world(fresh):
    return {"client": fresh, **_seed_world()}


def _seed_world() -> dict:
    """Known records around the 7-day window: in it, in the previous window, and just outside both."""
    now = utcnow()
    today = now.date()
    start = datetime.combine(today - timedelta(days=6), time.min)  # first moment of the 7-day period
    prev_end = now - timedelta(days=7)
    at = lambda days_ago, hour=0, minute=0: datetime.combine(today - timedelta(days=days_ago), time(hour, minute))  # noqa: E731
    rows = []
    patients = {f"pat_ins_{i}": f"Insight Patient {i}" for i in range(1, 7)}
    for pid, name in patients.items():
        rows.append(Patient(id=pid, mrn=f"MRN-{pid}", name=name, age=50, sex="F", created_at=start))
    enc = lambda eid, pid, ward, admitted, **kw: Encounter(  # noqa: E731
        id=eid, patient_id=pid, kind=kw.pop("kind", "IPD"), ward=ward, bed="1", attending=KIRAN, admitted_at=admitted, **kw)
    rows += [
        # This period, Ward T: three admissions (one exactly at the period's first moment), one discharge.
        enc("enc_ins_1", "pat_ins_1", T, start, status="active"),
        enc("enc_ins_2", "pat_ins_2", T, at(2, 8), status="active"),
        enc("enc_ins_3", "pat_ins_3", T, at(1, 8), status="discharged", discharged_at=now - timedelta(minutes=5)),
        # Previous period, Ward T: two admissions; the second right before the previous period's end.
        enc("enc_ins_4", "pat_ins_4", T, at(10, 9), status="discharged", discharged_at=at(9, 9)),
        enc("enc_ins_5", "pat_ins_5", T, prev_end - timedelta(minutes=1), status="closed", discharged_at=at(7, 23, 59)),
        # Just after the previous period's end and before this period: in neither.
        enc("enc_ins_6", "pat_ins_6", T, prev_end + timedelta(minutes=1), status="closed", discharged_at=prev_end + timedelta(minutes=2)),
        # Ward U, this period: one admission. An OPD visit is not an admission.
        enc("enc_ins_7", "pat_ins_6", U, at(0, 0, 1), status="active"),
        enc("enc_ins_8", "pat_ins_5", U, at(0, 0, 1), status="active", kind="OPD"),
    ]
    rows += [
        Alert(id="alr_ins_1", patient_id="pat_ins_1", encounter_id="enc_ins_1", rule_id="R2", dedupe_key="ins1", severity="critical",
              status="open", title="Penicillin with allergy", created_at=at(1, 10)),
        Alert(id="alr_ins_2", patient_id="pat_ins_2", encounter_id="enc_ins_2", rule_id="R5", dedupe_key="ins2", severity="warning",
              status="dismissed", dismissal_category="false_positive", title="Note contradicts allergy", created_at=at(2, 10), resolved_at=at(2, 12)),
        Alert(id="alr_ins_3", patient_id="pat_ins_2", encounter_id="enc_ins_2", rule_id="R3", dedupe_key="ins3", severity="warning",
              status="dismissed", dismissal_category="acted_on", title="Abnormal result", created_at=at(2, 10), resolved_at=at(2, 14)),
        Alert(id="alr_ins_4", patient_id="pat_ins_4", encounter_id="enc_ins_4", rule_id="R3", dedupe_key="ins4", severity="warning",
              status="resolved", title="Abnormal result", created_at=at(9, 10), resolved_at=at(9, 11)),
    ]
    rows += [
        # Open, overdue, assigned to the junior doctor: links pat_ins_1 to Kiran.
        Task(id="tsk_ins_1", patient_id="pat_ins_1", encounter_id="enc_ins_1", title="Repeat potassium", status="accepted",
             due_at=now - timedelta(hours=2), assigned_to=KIRAN, owner=KIRAN, assignee_role="junior_doctor", created_at=at(1, 9)),
        Task(id="tsk_ins_2", patient_id="pat_ins_2", encounter_id="enc_ins_2", title="Chart fluids", status="completed",
             due_at=at(1, 12), completed_at=at(1, 11), assigned_to=KIRAN, created_at=at(1, 9)),
        Task(id="tsk_ins_3", patient_id="pat_ins_2", encounter_id="enc_ins_2", title="Bloods", status="completed",
             due_at=at(1, 12), completed_at=at(1, 13), assigned_to=KIRAN, created_at=at(1, 9), escalated_at=at(1, 12, 30), escalation_level=1),
        Task(id="tsk_ins_4", patient_id="pat_ins_4", encounter_id="enc_ins_4", title="Old task", status="completed",
             due_at=at(9, 12), completed_at=at(9, 11), assigned_to=KIRAN, created_at=at(9, 9)),
    ]
    rows += [
        # Signed notes: two in this period (Arjun on pat_ins_2, active stay), one in the previous period.
        TimelineEvent(id="evt_ins_1", patient_id="pat_ins_2", encounter_id="enc_ins_2", type="progress_note", title="Progress note",
                      author_name=ARJUN, approved_by=ARJUN, approved_at=at(1, 10), status="approved"),
        TimelineEvent(id="evt_ins_2", patient_id="pat_ins_3", encounter_id="enc_ins_3", type="discharge_summary", title="Discharge summary",
                      author_name=ARJUN, approved_by=ARJUN, approved_at=at(0, 0, 2), status="approved"),
        TimelineEvent(id="evt_ins_3", patient_id="pat_ins_4", encounter_id="enc_ins_4", type="progress_note", title="Progress note",
                      author_name=ARJUN, approved_by=ARJUN, approved_at=at(9, 10), status="approved"),
        # The notes the two approved progress-note drafts below became (an approved draft always has one).
        TimelineEvent(id="evt_ins_4", patient_id="pat_ins_1", encounter_id="enc_ins_1", type="progress_note", title="Progress note",
                      author_name=ARJUN, approved_by=ARJUN, approved_at=at(1, 9, 30), status="approved"),
        TimelineEvent(id="evt_ins_5", patient_id="pat_ins_1", encounter_id="enc_ins_1", type="progress_note", title="Progress note",
                      author_name=ARJUN, approved_by=ARJUN, approved_at=at(1, 9, 45), status="approved"),
    ]
    rows += [
        # Rows as the app writes them (the PostgreSQL schema checks this in CI): an approved draft points at
        # the note it became, a rejected one carries its reason.
        Draft(id="drf_ins_1", feature="F4", patient_id="pat_ins_1", encounter_id="enc_ins_1", status="approved", created_at=at(1, 9),
              approved_by=ARJUN, committed_event_id="evt_ins_4"),
        Draft(id="drf_ins_2", feature="F4", patient_id="pat_ins_1", encounter_id="enc_ins_1", status="approved", edited_by=KIRAN, created_at=at(1, 9),
              approved_by=ARJUN, committed_event_id="evt_ins_5"),
        Draft(id="drf_ins_3", feature="F2", patient_id="pat_ins_2", encounter_id="enc_ins_2", status="rejected", created_at=at(2, 9),
              rejected_reason="History belongs to another patient"),
        Draft(id="drf_ins_4", feature="F2", patient_id="pat_ins_2", encounter_id="enc_ins_2", status="draft_ready", created_at=at(0, 0, 3)),
        # A billing review is not a note.
        Draft(id="drf_ins_5", feature="F12", patient_id="pat_ins_2", encounter_id="enc_ins_2", status="draft_ready", created_at=at(0, 0, 3)),
    ]
    rows += [
        Document(id="doc_ins_1", patient_id="pat_ins_1", encounter_id="enc_ins_1", filename="cbc.pdf", doc_type="lab_report",
                 ocr_status="needs_confirmation", uploaded_at=at(1, 8), uploaded_by=JUNIOR,
                 extracted={"fields": [{"name": "Hb", "value": "9.1", "confidence": 0.6}, {"name": "WBC", "value": "11", "confidence": 0.6}]}),
        CreditEntry(id="crd_ins_1", operation="discharge_summary", units=5, balance_after=4995, feature="F9", created_at=at(1, 10), patient_id="pat_ins_3"),
        CreditEntry(id="crd_ins_2", operation="report_reading", units=1, balance_after=4994, feature="F8", created_at=at(1, 11), patient_id="pat_ins_1"),
        CreditEntry(id="crd_ins_3", operation="voice_note", units=2, balance_after=4992, feature="F1", created_at=at(8, 10)),
    ]
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
    return {"now": now, "today": today, "start": start}


# --------------------------------------------------------------------------- periods and comparison
def test_period_cards_count_this_period_against_the_same_hours_before(world):
    cards = _get(world["client"], "overview", period="7d", ward=T)
    admissions = _metric(cards, "admissions")
    # enc_ins_1 sits exactly on the period's first moment and counts; enc_ins_6 falls between the periods.
    assert (admissions["current"], admissions["previous"]) == (3, 2)
    assert admissions["change"] == 1 and admissions["change_pct"] == 50 and admissions["basis"] == "measured"
    discharges = _metric(cards, "discharges")
    assert (discharges["current"], discharges["previous"]) == (1, 1)  # closed stays are not discharges
    assert (_metric(cards, "notes_signed")["current"], _metric(cards, "notes_signed")["previous"]) == (4, 1)
    assert _metric(cards, "discharge_summaries")["current"] == 1
    assert _metric(cards, "reports_received")["current"] == 1
    in_care = _metric(cards, "in_care")
    # In care at the end of each window: enc_ins_1 and enc_ins_2 now; enc_ins_5 a period earlier.
    assert in_care["basis"] == "derived" and (in_care["current"], in_care["previous"]) == (2, 1)
    assert in_care["change_pct"] == 100 and in_care["no_previous"] is False




def test_the_comparison_series_pairs_each_day_with_the_same_day_a_period_earlier(world):
    body = _get(world["client"], "comparison", period="7d", ward=T)
    series = _metric(body, "admissions")["series"]
    assert len(series) == 7
    for point in series:
        assert (datetime.fromisoformat(point["day"]) - datetime.fromisoformat(point["previous_day"])).days == 7
    by_day = {p["day"]: p for p in series}
    first = world["start"].date().isoformat()
    assert by_day[first]["current"] == 1  # enc_ins_1
    assert sum(p["current"] for p in series) == 3 and sum(p["previous"] for p in series) == 2
    rate = _metric(body, "on_time_rate")
    assert rate["basis"] == "derived" and rate["current"] == 50.0 and rate["previous"] == 100.0 and rate["change"] == -50.0
    resolution = _metric(body, "alert_resolution_hours")
    assert resolution["current"] == 3.0 and resolution["previous"] == 1.0
    assert _metric(body, "escalations")["current"] == 1
    assert _metric(body, "tasks_completed")["current"] == 2


def test_the_ward_filter_narrows_every_figure_and_registrations_have_no_ward(world):
    client = world["client"]
    t = _get(client, "overview", period="7d", ward=T)
    u = _get(client, "overview", period="7d", ward=U)
    assert _metric(t, "admissions")["current"] == 3 and _metric(u, "admissions")["current"] == 1
    registrations = _metric(u, "registrations")
    assert registrations["current"] is None and "no ward" in registrations["reason"] and registrations["not_ward_specific"]
    everyone = _get(client, "overview", period="7d")
    assert _metric(everyone, "registrations")["current"] >= 6
    wards = {row["ward"]: row for row in _get(client, "comparison", period="7d")["wards"]}
    assert (wards[T]["admissions"], wards[U]["admissions"], wards[T]["discharges"]) == (3, 1, 1)
    # The report's ward columns: critical alerts raised (alr_ins_1) and tasks on time (1 of 2).
    assert (wards[T]["critical_alerts_raised"], wards[T]["on_time_rate"], wards[U]["on_time_rate"]) == (1, 50.0, None)
    assert _get(client, "comparison")["occupancy"][T] == 2
    visit = _get(client, "overview", period="7d", ward=U, visit="OPD")
    assert _metric(visit, "admissions")["current"] == 0 and _metric(visit, "in_care")["current"] == 1


def test_an_empty_period_shows_zero_with_no_percentage(world):
    body = _get(world["client"], "comparison", period="today", ward=U)
    notes = _metric(body, "notes_signed")
    assert (notes["current"], notes["previous"], notes["change"], notes["change_pct"]) == (0, 0, 0, None)
    assert notes["no_previous"] is True and len(notes["series"]) == 1
    # Today so far against yesterday to the same time: Ward T admitted enc_ins_3 at 08:00 yesterday, none today.
    fell = _metric(_get(world["client"], "comparison", period="today", ward=T), "admissions")
    assert (fell["current"], fell["previous"], fell["change_pct"]) == (0, 1, -100)
    rate = _metric(body, "on_time_rate")
    assert rate["current"] is None and rate["reason"]
    empty = _get(world["client"], "overview", period="30d", ward="No Such Ward")
    assert all(card["current"] in (0, None) for card in empty["cards"])


# --------------------------------------------------------------------------- records
def test_record_lists_page_and_filter_by_day_and_ward(world):
    client = world["client"]
    first = _get(client, "records", kind="admissions", period="7d", ward=T, limit=2)
    assert first["total"] == 3 and len(first["records"]) == 2 and first["next_offset"] == 2
    rest = _get(client, "records", kind="admissions", period="7d", ward=T, limit=2, offset=2)
    assert len(rest["records"]) == 1 and rest["next_offset"] is None
    ids = {r["id"] for r in first["records"] + rest["records"]}
    assert ids == {"enc_ins_1", "enc_ins_2", "enc_ins_3"}
    day = _get(client, "records", kind="admissions", ward=T, day=world["start"].date().isoformat())
    assert [r["id"] for r in day["records"]] == ["enc_ins_1"]
    record = day["records"][0]
    assert set(record) == {"id", "patient_id", "patient_name", "mrn", "ward", "bed", "visit", "browsable",
                           "title", "detail", "at", "by", "status"}
    assert record["patient_name"] == "Insight Patient 1" and record["ward"] == T
    by_rule = _get(client, "records", kind="alerts_raised", ward=T, rule="R3")
    assert [r["id"] for r in by_rule["records"]] == ["alr_ins_3"]
    previous_day = _get(client, "records", kind="admissions", ward=T, day=(world["today"] - timedelta(days=10)).isoformat())
    assert [r["id"] for r in previous_day["records"]] == ["enc_ins_4"]


def test_unknown_record_lists_and_periods_are_refused(world):
    client = world["client"]
    assert client.get("/api/insights/records", params={"kind": "salaries"}, headers=user(ADMIN)).status_code == 400
    assert client.get("/api/insights/overview", params={"period": "year"}, headers=user(ADMIN)).status_code == 422
    assert client.get("/api/insights/records", params={"kind": "admissions", "limit": 500}, headers=user(ADMIN)).status_code == 422


# --------------------------------------------------------------------------- right now and health (Features 1 and 3)
def test_right_now_tiles_count_the_hospital_with_their_details(fresh):
    before = {t["key"]: t for t in _get(fresh, "overview")["tiles"]}
    _seed_world()
    body = _get(fresh, "overview")
    tiles = {t["key"]: t for t in body["tiles"]}
    assert tiles["critical_alerts"]["value"] - before["critical_alerts"]["value"] == 1
    assert " open · oldest " in tiles["critical_alerts"]["note"]
    assert tiles["overdue_tasks"]["value"] - before["overdue_tasks"]["value"] == 1
    assert tiles["overdue_tasks"]["note"].endswith("escalated")
    assert tiles["analysis_to_review"]["value"] - before["analysis_to_review"]["value"] == 1  # F12 is not a note
    assert tiles["analysis_to_review"]["note"].startswith("oldest ")
    assert tiles["in_care"]["value"] - before["in_care"]["value"] == 4 and tiles["in_care"]["breakdown"][T] == 2
    # Every known ward is listed, empty ones with 0, and the tile has no status.
    assert set(insights.filter_options(insights.Data(SessionLocal()))["wards"]) <= set(tiles["in_care"]["breakdown"])
    assert "status" not in tiles["in_care"]
    assert tiles["revenue_at_risk"]["label_note"] == "Demo bill data" and "findings" in tiles["revenue_at_risk"]["note"]
    assert tiles["hmis"]["display"] == "Not connected" and tiles["hmis"]["status"] == "no_data" and tiles["hmis"]["reason"]
    drawer = _get(fresh, "records", kind="critical_alerts", ward=T)
    assert [r["id"] for r in drawer["records"]] == ["alr_ins_1"] and drawer["records"][0]["open_for"]
    overdue = _get(fresh, "records", kind="overdue_tasks", ward=T)["records"][0]
    assert overdue["id"] == "tsk_ins_1" and overdue["overdue_by"] == "2 h" and overdue["escalation_level"] == 0
    review = _get(fresh, "records", kind="analysis_to_review", ward=T)["records"]
    assert [(r["id"], r["detail"]) for r in review] == [("drf_ins_4", "Ready")] and review[0]["age"]
    in_care = _get(fresh, "records", kind="in_care", ward=T)["records"]
    assert {r["id"]: r["days_admitted"] for r in in_care} == {"enc_ins_1": 7, "enc_ins_2": 3}


# Provisional targets (product owner, 2026-12-14): one value per status for every numeric indicator.
HEALTH_CASES = [
    ("critical_alerts", 0, "green"), ("critical_alerts", 2, "amber"), ("critical_alerts", 3, "red"),
    ("overdue_tasks", 0, "green"), ("overdue_tasks", 3, "amber"), ("overdue_tasks", 4, "red"),
    ("analysis_to_review", 2, "green"), ("analysis_to_review", 5, "amber"), ("analysis_to_review", 6, "red"),
    ("discharge_blockers", 0, "green"), ("discharge_blockers", 1, "amber"), ("discharge_blockers", 2, "red"),
    ("revenue_at_risk", 48600, "not_set"), ("revenue_at_risk", 0, "not_set"),
]


@pytest.mark.parametrize("key, value, status", HEALTH_CASES)
def test_each_indicator_turns_green_amber_red_against_the_provisional_targets(key, value, status):
    assert insights._health(key, value) == status


@pytest.mark.parametrize("key", [k for k in insights.HEALTH_INDICATORS if k != "hmis"])
def test_an_indicator_without_a_value_has_no_data(key):
    assert insights._health(key, None) == "no_data"


def test_targets_are_provisional_and_described_in_words():
    assert insights.THRESHOLDS_PROVISIONAL and "provisional" in insights.TARGETS_NOTE
    assert insights.target("critical_alerts") == {"green": "0", "amber": "1–2", "red": "3 or more"}
    assert insights.target("analysis_to_review") == {"green": "0–2", "amber": "3–5", "red": "6 or more"}
    assert insights.target("discharge_blockers") == {"green": "0", "amber": "1", "red": "2 or more"}
    assert insights.target("revenue_at_risk") is None  # Target not set
    assert insights.target("hmis") == insights.HMIS_TARGET


@pytest.mark.parametrize("status", ["green", "amber", "red"])
def test_the_dashboard_tile_and_headline_follow_the_target(fresh, monkeypatch, status):
    _seed_world()  # one open critical alert at least
    value = next(t for t in _get(fresh, "health")["indicators"] if t["key"] == "critical_alerts")["value"]
    assert value >= 1
    limits = {"green": (value, value + 1), "amber": (value - 1, value), "red": (value - 1, value - 1)}[status]
    monkeypatch.setitem(insights.THRESHOLDS, "critical_alerts", {"green_max": limits[0], "amber_max": limits[1]})
    body = _get(fresh, "health")
    tile = next(t for t in body["indicators"] if t["key"] == "critical_alerts")
    assert tile["status"] == status
    statuses = [t["status"] for t in body["indicators"]]
    assert body["health"][status] == statuses.count(status)
    assert body["health"]["measured"] == 6 - statuses.count("no_data")


def test_the_health_endpoint_lists_six_indicators_with_reason_and_target(fresh):
    body = _get(fresh, "health")
    by_key = {t["key"]: t for t in body["indicators"]}
    assert list(by_key) == list(insights.HEALTH_INDICATORS)
    assert by_key["revenue_at_risk"]["status"] == "not_set" and by_key["revenue_at_risk"]["target"] is None
    assert by_key["hmis"]["status"] == "no_data" and by_key["hmis"]["reason"] == "No hospital system is connected"
    for key in ("critical_alerts", "overdue_tasks", "analysis_to_review", "discharge_blockers"):
        assert by_key[key]["status"] == insights._health(key, by_key[key]["value"]) and by_key[key]["target"]
        assert by_key[key]["counts"]
    health = body["health"]
    assert health["provisional"] is True and health["targets_note"] == insights.TARGETS_NOTE
    assert health["indicators"] == 6 and health["no_data"] == 1 and health["measured"] == 5
    assert sum(health[s] for s in ("green", "amber", "red", "not_set", "no_data")) == 6


def test_hmis_link_is_no_data_until_connected_then_green_amber_red(fresh, monkeypatch):
    def hmis() -> dict:
        return next(t for t in _get(fresh, "health")["indicators"] if t["key"] == "hmis")

    monkeypatch.delenv("FHIR_BASE_URL", raising=False)
    assert hmis()["status"] == "no_data"
    monkeypatch.setenv("FHIR_BASE_URL", "http://hmis.example.test/fhir")
    tile = hmis()
    assert (tile["status"], tile["display"], tile["note"]) == ("green", "Connected", "never synced")
    with SessionLocal() as db:
        db.add(IntegrationSync(id="syn_ins_1", system="hospital", status="ok", created=4, skipped=1,
                               started_at=utcnow() - timedelta(minutes=11), finished_at=utcnow() - timedelta(minutes=11)))
        db.add(OutboundMessage(id="out_ins_1", resource_type="Observation", status="queued", attempts=1))
        db.commit()
    tile = hmis()
    assert tile["status"] == "amber" and tile["note"] == "last sync 11 min ago · 1 waiting"
    with SessionLocal() as db:
        db.add(OutboundMessage(id="out_ins_2", resource_type="Encounter", status="failed", attempts=3, last_error="timeout"))
        db.commit()
    tile = hmis()
    assert tile["status"] == "red" and "1 failed" in tile["note"]
    drawer = _get(fresh, "records", kind="hmis")
    assert drawer["summary"]["last_sync"] == {"created": 4, "skipped": 1, "errors": 0}
    assert {(r["id"], r["status"], r["attempts"]) for r in drawer["records"]} == {("out_ins_1", "Waiting", 1), ("out_ins_2", "Failed", 3)}
    with SessionLocal() as db:
        db.query(OutboundMessage).filter(OutboundMessage.id.in_(["out_ins_1", "out_ins_2"])).delete()
        db.add(IntegrationSync(id="syn_ins_2", system="hospital", status="failed", started_at=utcnow()))
        db.commit()
    tile = hmis()
    assert (tile["status"], tile["display"]) == ("red", "Sync failed")


def test_discharge_blockers_list_stays_with_a_summary_started_and_what_holds_them(world):
    client = world["client"]
    with SessionLocal() as db:
        db.add(Draft(id="drf_ins_9", feature="F9", patient_id="pat_ins_1", encounter_id="enc_ins_1", status="draft_ready",
                     created_at=world["now"] - timedelta(hours=1)))
        db.commit()
    tile = next(t for t in _get(client, "overview")["tiles"] if t["key"] == "discharge_blockers")
    assert " of " in tile["note"] and "with a summary started" in tile["note"]
    drawer = _get(client, "records", kind="discharge_blockers", ward=T)
    assert drawer["summary"] == {"blocked": 1, "started": 1}
    row = drawer["records"][0]
    assert row["id"] == "enc_ins_1" and row["ready"] is False and row["missing"]
    assert "1 open critical alerts" in row["warnings"] and "1 open tasks" in row["warnings"]


def test_all_time_starts_at_the_first_record_and_has_no_previous_period(world):
    now = datetime(2026, 12, 14, 10, 30)
    w = insights.window("all", now, datetime(2026, 12, 1).date())
    assert w.start == datetime(2026, 12, 1) and len(w.days) == 14 and w.prev_start is None and not w.compare
    assert w.as_dict()["previous_start"] is None
    client = world["client"]
    cards = _get(client, "overview", period="all", ward=T)
    admissions = _metric(cards, "admissions")
    # Every Ward T admission on record: this period, the previous one and the one between.
    assert admissions["current"] == 6 and admissions["previous"] is None and admissions["compare"] is False
    assert admissions["change"] is None and admissions["change_pct"] is None
    series = _metric(_get(client, "comparison", period="all", ward=T), "admissions")["series"]
    assert sum(p["current"] for p in series) == 6 and all(p["previous"] is None for p in series)
    ids = {r["id"] for r in _get(client, "records", kind="admissions", period="all", ward=T, limit=100)["records"]}
    assert {"enc_ins_4", "enc_ins_5", "enc_ins_6"} <= ids
    assert _get(client, "performance", period="all")["notes"]["generated"] >= 4
    assert client.get("/api/insights/credits", params={"period": "all"}, headers=user(ADMIN)).status_code == 422


# --------------------------------------------------------------------------- staff
def test_staff_are_linked_to_patients_by_open_tasks_and_notes_in_the_current_stay(world):
    body = _get(world["client"], "doctors", period="7d")
    people = {p["name"]: p for p in body["staff"]}
    assert set(people) == {"Dr. Arjun Rao", "Dr. Kiran Patel", "Nurse Anita Rao"}  # the Admin is not staff here
    assert "pat_ins_1" in people[KIRAN]["patient_ids"]  # open task
    assert "pat_ins_2" not in people[KIRAN]["patient_ids"]  # only completed tasks there
    assert "pat_ins_2" in people[ARJUN]["patient_ids"]  # signed a note in the active stay
    assert "pat_ins_3" not in people[ARJUN]["patient_ids"] and "pat_ins_4" not in people[ARJUN]["patient_ids"]  # stays ended
    assert people[KIRAN]["open_tasks"] >= 1
    detail = _get(world["client"], "doctors", period="7d", user_id="u_arjun")["person"]
    assert {r["id"] for r in detail["notes_signed"]} == {"evt_ins_1", "evt_ins_2", "evt_ins_4", "evt_ins_5"}
    assert "drf_ins_4" in {r["id"] for r in detail["awaiting_approval"]}  # the senior signs F2
    kiran = _get(world["client"], "doctors", user_id="u_kiran")["person"]
    assert "tsk_ins_1" in {r["id"] for r in kiran["open_tasks"]} and "drf_ins_4" not in {r["id"] for r in kiran["awaiting_approval"]}
    assert world["client"].get("/api/insights/doctors", params={"user_id": "u_meera"}, headers=user(ADMIN)).status_code == 404


# --------------------------------------------------------------------------- performance
def test_medibytes_performance_counts_notes_documents_and_safety(world):
    body = _get(world["client"], "performance", period="7d", ward=T)
    notes = body["notes"]
    assert (notes["generated"], notes["approved_unchanged"], notes["edited"], notes["rejected"], notes["pending"]) == (4, 1, 1, 1, 1)
    assert notes["approval_rate"] == 33.3 and notes["correction_rate"] == 25.0
    rules = {r["rule_id"]: r for r in body["safety"]["rules"]}
    assert (rules["R2"]["raised"], rules["R5"]["raised"], rules["R3"]["raised"]) == (1, 1, 1)
    assert rules["R5"]["false_positive"] == 1 and rules["R5"]["false_positive_rate"] == 100.0
    assert rules["R3"]["false_positive_rate"] == 0.0 and rules["R1"]["false_positive_rate"] is None
    assert body["safety"]["contradictions"] == 2
    assert body["documents"]["read"] == 1
    drawer = _get(world["client"], "records", kind="drafts_edited", ward=T)
    assert [r["id"] for r in drawer["records"]] == ["drf_ins_2"]
    assert drawer["records"][0]["feature"] == "F4"  # "Open to review" opens that feature's page
    waiting = _get(world["client"], "records", kind="analysis_to_review", ward=T)
    assert {(r["id"], r["feature"]) for r in waiting["records"]} == {("drf_ins_4", "F2")}  # F12 is billing, not a note


def test_document_corrections_are_counted_from_the_first_confirmation_that_kept_the_old_value(world):
    client = world["client"]
    before = _get(client, "performance", ward=T)["documents"]
    assert before["values_corrected"] is None and before["corrections_counted_from"] is None and before["corrections_reason"]
    senior = {**user(SENIOR), "X-Patient-Id": "pat_ins_1"}
    assert client.post("/api/documents/doc_ins_1/confirm-field", json={"index": 0, "value": "9.4"}, headers=senior).status_code == 200
    assert client.post("/api/documents/doc_ins_1/confirm-field", json={"index": 1}, headers=senior).status_code == 200
    with SessionLocal() as db:
        entries = db.query(AuditEntry).filter(AuditEntry.entity_id == "doc_ins_1", AuditEntry.action == "document_field_confirmed").all()
    assert sorted((e.before["value"], e.after["value"]) for e in entries) == [("11", "11"), ("9.1", "9.4")]
    after = _get(client, "performance", ward=T)["documents"]
    assert (after["values_confirmed"], after["values_corrected"]) == (2, 1) and after["corrections_counted_from"]
    drawer = _get(client, "records", kind="values_corrected", ward=T)
    assert [r["detail"] for r in drawer["records"]] == ["Hb: 9.1 → 9.4"]


# --------------------------------------------------------------------------- credits
def test_credit_usage_by_operation_day_and_history(world):
    body = _get(world["client"], "credits", period="7d")
    assert body["used"] >= 6 and body["used_previous"] >= 2
    ops = {row["operation"]: row for row in body["by_operation"]}
    assert ops["discharge_summary"]["credits"] >= 5 and ops["report_reading"]["count"] >= 1
    yesterday = (world["today"] - timedelta(days=1)).isoformat()
    assert next(p for p in body["series"] if p["day"] == yesterday)["current"] >= 6
    assert {"crd_ins_1", "crd_ins_2"} <= {row["id"] for row in body["history"]}
    assert "crd_ins_3" not in {row["id"] for row in body["history"]}  # previous period
    assert body["packs"] == [5000, 15000, 50000] and body["notes"]


# --------------------------------------------------------------------------- claims
def test_claims_count_prepared_reviews_by_period_and_report_deductions_as_not_recorded(fresh):
    now = utcnow()
    with SessionLocal() as db:
        db.add_all([
            ClaimReview(id="clm_ins_1", patient_id="pat_ravi", status="ready", prepared_at=now - timedelta(hours=1), created_at=now - timedelta(hours=1)),
            ClaimReview(id="clm_ins_2", patient_id="pat_ravi", status="ready", prepared_at=now - timedelta(days=3), created_at=now - timedelta(days=3)),
            ClaimReview(id="clm_ins_3", patient_id="pat_ravi", status="ready", prepared_at=now - timedelta(days=10), created_at=now - timedelta(days=10)),
        ])
        db.commit()
    week = _get(fresh, "claims", period="7d")
    assert week["claims"] == 2 and week["claims_previous"] == 1
    assert sum(point["current"] for point in week["series"]) == 2 and len(week["series"]) == 7
    assert _get(fresh, "claims", period="30d")["claims"] == 3
    # No insurer settlement data exists, so no deduction figure is made up.
    assert week["deductions"] is None and "Not recorded" in week["deductions_reason"]
