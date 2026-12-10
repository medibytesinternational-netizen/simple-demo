"""Audit F-15 and F-16: the claim pack and the other checks must give one answer for the same record."""

from __future__ import annotations

from datetime import datetime

from app.db import SessionLocal
from app.models import BillLineItem, Encounter, TimelineEvent
from app.routes.common import _state
from app.services.leakage import leakage
from app.services.revenue import claim_prep
from app.services.rules import _findings

from .helpers import inject_event


def _both():
    db = SessionLocal()
    try:
        patient, encounter, state = _state(db)
        return claim_prep(db, patient, encounter, state), leakage(db, patient, encounter, state)
    finally:
        db.close()


def _assert_same(prep: dict, leak: dict) -> None:
    unbilled = sorted((f["code"], f["procedure"]) for f in leak["findings"] if f["billing_status"] == "unbilled")
    under = sorted(
        (f["code"], f["billed_amount"], f["expected_amount"], f["variance"])
        for f in leak["findings"] if f["billing_status"] == "underbilled"
    )
    assert sorted((i["code"], i["procedure"]) for i in prep["unbilled_procedures"]) == unbilled
    assert sorted(
        (i["code"], i["billed_amount"], i["expected_amount"], i["variance"]) for i in prep["underbilled_items"]
    ) == under
    assert prep["underbilled_amount"] == round(sum(v for *_, v in under), 2)


def test_claim_pack_and_leakage_report_the_same_gaps_for_the_seeded_patient(client):
    prep, leak = _both()
    assert prep["unbilled_procedures"] and prep["underbilled_items"]
    _assert_same(prep, leak)


def test_claim_pack_follows_the_tariff_not_the_typed_line_price(client):
    db = SessionLocal()
    try:
        # Two whole bed-days at the ROOM2 tariff (3500) = 7000; the line's typed expected 9000 must not count.
        enc = db.get(Encounter, "enc_ipd_1")
        enc.admitted_at, enc.discharged_at = datetime(2026, 10, 18, 9, 0), datetime(2026, 10, 20, 10, 0)
        room = db.get(BillLineItem, "bill_room")
        room.amount, room.expected_amount = 6000, 9000
        db.commit()
    finally:
        db.close()
    prep, leak = _both()
    _assert_same(prep, leak)
    room_rows = [i for i in prep["underbilled_items"] if i["code"] == "ROOM2"]
    assert [(i["expected_amount"], i["variance"]) for i in room_rows] == [(7000, 1000)]


def test_expected_amount_of_zero_is_not_treated_as_missing(client):
    db = SessionLocal()
    try:
        db.get(BillLineItem, "bill_nursing").expected_amount = 0  # billed 1500
        db.commit()
    finally:
        db.close()
    prep, leak = _both()
    # Task 3B: typed line prices no longer feed the total, so a typed 0 neither zeroes nor changes it:
    # bill 13900 + tariff gaps 5700 (debridement unbilled 3500, J01 short 1000, PT01 short 1200).
    assert prep["expected_total_amount"] == prep["total_amount"] + leak["leakage_amount"] == 13900 + 5700


def test_expected_total_is_the_bill_plus_tariff_gaps_and_ignores_typed_prices(client):
    db = SessionLocal()
    try:  # two whole bed-days (tariff 2 x 3500 = 7000), billed as three (10500), with a typed expected of 99999
        enc = db.get(Encounter, "enc_ipd_1")
        enc.admitted_at, enc.discharged_at = datetime(2026, 10, 18, 9, 0), datetime(2026, 10, 20, 10, 0)
        room = db.get(BillLineItem, "bill_room")
        room.amount, room.expected_amount = 10500, 99999
        db.commit()
    finally:
        db.close()
    prep, leak = _both()
    gaps = sorted((f["billing_status"], f["code"], f["variance"]) for f in leak["findings"] if f["variance"])
    assert gaps == [
        ("unbilled", "97597", 3500),      # debridement recorded, not billed: included at tariff
        ("underbilled", "J01", 1000),     # billed 3200, tariff 4200: shortfall included
        ("underbilled", "PT01", 1200),    # billed 1200, tariff 2400: shortfall included
        ("unsupported", "ROOM2", -3500),  # one bed-day too many: reported here, not subtracted below
    ]
    assert prep["total_amount"] == 10500 + 3200 + 1500 + 1200
    # 16400 + 3500 + 1000 + 1200; the typed 99999 and the overbilled room day play no part.
    assert prep["expected_total_amount"] == 22100


def test_nursing_summary_saying_no_known_allergies_raises_both_the_billing_conflict_and_r5(client):
    db = SessionLocal()
    try:  # set the seeded contradicting note aside so only the injected summary can fire
        db.get(TimelineEvent, "evt_seed_nursing_contradiction").status = "superseded"
        db.commit()
    finally:
        db.close()
    note_id = inject_event(
        type="nursing_summary",
        title="Nursing shift summary",
        body_text="Stable overnight. No known allergies.",
        payload={},
        source="test_feed",
        author_type="human",
        author_name="Test nurse",
        occurred_at=datetime(2026, 10, 20, 9, 0),
    )
    db = SessionLocal()
    try:
        patient, encounter, state = _state(db)
        assert patient.allergies
        prep = claim_prep(db, patient, encounter, state)
        r5 = [f for f in _findings(db, patient, encounter, state) if f.rule_id == "R5"]
    finally:
        db.close()
    assert [c["evidence_event_ids"][1] for c in prep["contradictions"] if c["id"].startswith("contradiction_allergy")] == [note_id]
    assert [(f.key, f.severity) for f in r5] == [(f"rule:R5:{note_id}", "critical")]


def test_an_unbilled_service_with_no_source_event_has_no_made_up_event_id(client):
    db = SessionLocal()
    try:  # two whole bed-days, no room line on the bill, and no admission note or discharge summary to cite
        enc = db.get(Encounter, "enc_ipd_1")
        enc.admitted_at, enc.discharged_at = datetime(2026, 10, 18, 9, 0), datetime(2026, 10, 20, 10, 0)
        db.delete(db.get(BillLineItem, "bill_room"))
        for event in db.query(TimelineEvent).filter(
            TimelineEvent.encounter_id == "enc_ipd_1", TimelineEvent.type.in_(["admission_note", "discharge_summary"])
        ):
            event.status = "superseded"
        db.commit()
    finally:
        db.close()
    prep, _ = _both()
    room = [i for i in prep["unbilled_procedures"] if i["code"] == "ROOM2"]
    assert [(str(i.get("id", "")).startswith("leak_"), i["event_id"], i["evidence_event_ids"]) for i in room] == [
        (True, None, [])
    ]
    db = SessionLocal()
    try:
        cited = [i["event_id"] for i in prep["unbilled_procedures"] if i["event_id"] is not None]
        assert cited and all(db.get(TimelineEvent, event_id) for event_id in cited)  # only real timeline events
    finally:
        db.close()
