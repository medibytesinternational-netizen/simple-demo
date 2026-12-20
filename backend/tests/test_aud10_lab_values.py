"""AUD-10: lab flags and the metformin/eGFR rule read signs ("<15", ">200") and refuse to guess."""

from __future__ import annotations

import itertools
import re

import pytest

from app.models import Encounter, Patient
from app.routes.documents import _lab_flag
from app.services import rules


def _old_flag(value, reference: str) -> str:
    """The flag routine as it was before AUD-10, kept as the oracle for ordinary numbers."""
    try:
        numeric = float(str(value).lstrip("<>").strip())
    except (TypeError, ValueError):
        return "unknown"
    text = reference.strip()
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if len(numbers) >= 2:
        low, high = numbers[0], numbers[1]
        return "low" if numeric < low else "high" if numeric > high else "normal"
    if len(numbers) == 1:
        if text.startswith(">"):
            return "normal" if numeric > numbers[0] else "low"
        if text.startswith("<"):
            return "normal" if numeric < numbers[0] else "high"
    return "unknown"


# ---- ordinary results behave exactly as before -------------------------------------------------
ORDINARY_VALUES = ["0", "0.4", "0.7", "1", "1.3", "1.4", "5", "5.9", "12", "29", "30", "90", "91", "250", "7.35"]
ORDINARY_RANGES = ["0.7-1.3", "0.7 - 1.3", "3.5 to 5.1", "70 – 100", "12-16 g/dL", "> 90", "< 5", "< 200 mg/dL", "", "see report", "n/a"]


@pytest.mark.parametrize("value,reference", list(itertools.product(ORDINARY_VALUES, ORDINARY_RANGES)))
def test_ordinary_numbers_flag_as_before(value, reference):
    old = _old_flag(value, reference)
    assert _lab_flag(value, reference) == old


def test_the_one_documented_change_is_the_equals_edge():
    assert _old_flag("90", ">=90") == "low"  # the old code dropped the "="
    assert _lab_flag("90", ">=90") == "normal"
    assert _lab_flag("90", "<=90") == "normal"
    assert _lab_flag("90", "> 90") == "low"  # unchanged


def test_rows_with_a_single_number_and_no_sign_stay_unknown():
    assert _lab_flag("5", "5") == "unknown"
    assert _lab_flag("5", "up to 5") == "unknown"


# ---- censored results ("<15", ">200") ---------------------------------------------------------
@pytest.mark.parametrize(
    "value,reference,expected",
    [
        ("<15", "> 90", "low"),  # eGFR: below 15, so certainly below 90
        ("<10", "0.7-1.3", "unknown"),  # could be 0.2 (low) or 0.9 (normal): never guess
        ("<0.7", "0.7-1.3", "low"),
        ("<0.5", "0.7-1.3", "low"),
        ("<=0.7", "0.7-1.3", "unknown"),  # 0.7 itself is normal
        (">200", "< 200", "high"),
        (">200", "0.7-1.3", "high"),
        (">1.3", "0.7-1.3", "high"),
        (">=1.3", "0.7-1.3", "unknown"),
        (">0.1", "0.7-1.3", "unknown"),
        ("<45", "> 90", "low"),
        ("> 200", "< 200", "high"),
        ("≥90", "> 90", "unknown"),
        ("≤5", "0.7-1.3", "unknown"),
    ],
)
def test_censored_results(value, reference, expected):
    assert _lab_flag(value, reference) == expected


# ---- signed ranges and values ------------------------------------------------------------------
@pytest.mark.parametrize(
    "value,reference,expected",
    [
        ("0", "-2 to 2", "normal"),
        ("-3", "-2 to 2", "low"),
        ("3", "-2 to 2", "high"),
        ("-1.5", "-2--1", "normal"),
        ("-0.5", "-2--1", "high"),
        ("-2.5", "-2 - -1", "low"),
        ("-3", "> -2", "low"),
    ],
)
def test_signed_values_and_ranges(value, reference, expected):
    assert _lab_flag(value, reference) == expected


# ---- things that are not numbers ---------------------------------------------------------------
@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity", "", "pending", None, "<", "<<5", "5 5", True])
def test_non_numbers_are_unknown(value):
    assert _lab_flag(value, "0.7-1.3") == "unknown"


def test_a_range_that_runs_backwards_is_unknown():
    assert _lab_flag("5", "10-1") == "unknown"


# ---- R1: metformin while eGFR is below 30 ------------------------------------------------------
def _r1(db, egfr_value, name="eGFR", drug="Metformin"):
    patient = db.query(Patient).first()
    encounter = db.query(Encounter).first()
    state = {
        "latest_labs": [{"name": name, "value": egfr_value, "event_id": "evt_lab"}],
        "active_meds": [{"drug": drug, "event_id": "evt_med", "status": "active"}],
    }
    return [f for f in rules._findings(db, patient, encounter, state) if f.rule_id == "R1"]


@pytest.fixture()
def db(client):
    from app.db import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.mark.parametrize("value", ["29", "15", "12.5", "<15", "<29", "<30", "< 10", "≤20", "<=29"])
def test_r1_fires_when_egfr_is_certainly_below_30(db, value):
    found = _r1(db, value)
    assert len(found) == 1
    assert found[0].severity == "critical"


@pytest.mark.parametrize("value", ["30", "31", "60", "<45", "<=30", "<=45", ">10", ">=10", ">15", "nan", "inf", "", "pending", None])
def test_r1_stays_quiet_when_egfr_is_not_certainly_below_30(db, value):
    assert _r1(db, value) == []


def test_r1_message_keeps_its_wording_for_a_plain_number(db):
    (finding,) = _r1(db, "22")
    assert "latest eGFR is 22 mL/min/1.73m²" in finding.explanation


def test_r1_message_shows_the_reported_value_for_a_censored_result(db):
    (finding,) = _r1(db, "<15")
    assert "latest eGFR is <15 mL/min/1.73m²" in finding.explanation


def test_r1_needs_metformin(db):
    assert _r1(db, "<15", drug="Insulin glargine") == []
