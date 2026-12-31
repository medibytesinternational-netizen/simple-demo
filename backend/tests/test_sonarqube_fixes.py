"""Bugs found by the SonarQube scan: slow text patterns, and refusals that lost their CORS headers."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path

import pytest

from app.services.intake import parse_document
from app.services.ocr import _confidence, collected_date, parse_prescription_lines

ORIGIN = "http://localhost:5173"


@pytest.mark.parametrize("line", [
    "Phone: 98765 43210", "phone 98765 43210", "Mobile no. : 98765 43210", "Mob. no 98765 43210",
    "Tel - 98765 43210", "Contact   no.   :   98765 43210",
])
def test_phone_formats_are_still_read(line):
    assert parse_document(line)["phone"]["value"] == "98765 43210"


@pytest.mark.parametrize("line", [
    "Collected: 12 Oct 2026", "Collected on 12 Oct 2026", "Collected date: 12 Oct 2026", "collected - 12 October 2026",
    "Collected12 Oct 2026", "Collected   on   :   12   Oct   2026",
])
def test_collected_date_formats_are_still_read(line):
    assert collected_date(line, "fallback") == "2026-10-12"


@pytest.mark.parametrize("line, sex", [
    ("Sex: F", "Female"), ("Gender - Male", "Male"), ("sex M", "Male"), ("Gender   :   other", "Other"),
])
def test_sex_formats_are_still_read(line, sex):
    assert parse_document(line)["sex"]["value"] == sex


@pytest.mark.parametrize("line", ["Allergies: Penicillin", "Allergy to: Penicillin", "allergy   to   -   Penicillin"])
def test_allergy_formats_are_still_read(line):
    assert parse_document(line)["allergies"]["value"] == ["Penicillin"]


@pytest.mark.parametrize("line, frequency", [
    ("Metformin 500 mg BD", "BD"), ("Metformin 500 mg", ""), ("Metformin 500 mg twice a day   after food", "twice a day   after food"),
])
def test_prescription_lines_are_still_read(line, frequency):
    [field] = parse_prescription_lines([line], "2026-10-12")
    assert (field["name"], field["value"], field["reference_range"]) == ("Metformin", "500 mg", frequency)


@pytest.mark.parametrize("read", [
    lambda: parse_document("phone" + " " * 1000 + "x"),
    lambda: collected_date("Collected" + " " * 1000 + "x", "fallback"),
    lambda: parse_document("sex" + " " * 20000 + "x"),
    lambda: parse_document("age" + " " * 20000 + "x"),
    lambda: parse_document("allergy" + " " * 20000 + "x"),
    lambda: parse_prescription_lines(["abc 5 mg a" + " " * 20000 + "x"], "2026-10-12"),
], ids=["phone", "collected", "sex", "age", "allergy", "prescription"])
def test_a_long_run_of_spaces_does_not_stall_the_reader(read):
    started = time.perf_counter()
    read()
    assert time.perf_counter() - started < 0.5


def test_a_refusal_carries_the_cors_and_security_headers(client):
    response = client.get("/api/patients", headers={"Origin": ORIGIN, "X-User-Id": ""})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_too_large_request_carries_the_cors_headers(client):
    response = client.post("/api/patients", content=b"x" * (5 * 1024 * 1024), headers={"Origin": ORIGIN})
    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == ORIGIN


def test_an_unlisted_origin_is_still_not_allowed(client):
    response = client.get("/api/health", headers={"Origin": "https://example.com"})
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("line, name", [
    ("Name: Mr. Ravi Menon   Age: 58", "Ravi Menon"), ("Patient name - Asha Rao sex F", "Asha Rao"), ("Name: Asha Rao", "Asha Rao"),
])
def test_names_are_still_read(line, name):
    assert parse_document(line)["name"]["value"] == name


@pytest.mark.parametrize("line", ["Age/Sex: 58/M", "Age / Sex - 58 yrs / Male", "age/gender 58 years/male", "Age/Sex:58y/M"])
def test_age_and_sex_are_still_read(line):
    fields = parse_document(line)
    assert (fields["age"]["value"], fields["sex"]["value"]) == (58, "Male")


@pytest.mark.parametrize("line", ["Age: 58", "Age 58", "age - 58 years", "Age58", "Age  :  58"])
def test_an_age_on_its_own_is_still_read(line):
    assert parse_document(line)["age"]["value"] == 58


@pytest.mark.parametrize("value, expected", [
    (0.7, 0.7), ("0.7", 0.7), (5, 1.0), (-1, 0.0), (float("nan"), 0.0), ("nan", 0.0), ("high", 0.0), (None, 0.0),
])
def test_an_unreadable_confidence_counts_as_none(value, expected):
    assert _confidence(value) == expected


def test_clinical_database_text_is_still_normalised():
    path = Path(__file__).resolve().parents[2] / "docs/postgresql/clinical-db/tools/project.py"
    spec = importlib.util.spec_from_file_location("clinical_db_project", path)
    project = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(project)
    assert project.norm("  Type 2   Diabetes.;,: ") == "type 2 diabetes"
    assert project.norm("e.g. rash") == "e.g. rash"
