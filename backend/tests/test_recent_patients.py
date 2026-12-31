"""Recently viewed patients (routes/recent_patients.py): each person's own list, newest first, no duplicates,
at most 20, and only patients the person may open."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.db import SessionLocal
from app.models import Patient, RecentPatient

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, acting_as
from .test_phase2_auth import CSRF, PASSWORD, browser, sign_in  # noqa: F401  (browser is a fixture)


def ids(client) -> list[str]:
    response = client.get("/api/recent-patients")
    assert response.status_code == 200, response.text
    return [row["patient_id"] for row in response.json()["patients"]]


def view(client, patient_id: str):
    return client.post(f"/api/recent-patients/{patient_id}", headers=CSRF)


def add_patient(client, name: str) -> str:
    with acting_as(client, ADMIN):
        response = client.post("/api/patients", json={"name": name, "age": 40, "sex": "Female", "allergies": ["Penicillin - rash"]})
    assert response.status_code == 200, response.text
    return response.json()["patient"]["id"]


def test_the_list_starts_empty(client):
    assert ids(client) == []


def test_opening_a_patient_records_it(client):
    assert view(client, "pat_ravi").status_code == 200
    assert ids(client) == ["pat_ravi"]
    row = client.get("/api/recent-patients").json()["patients"][0]
    assert set(row) == {"patient_id", "viewed_at"}  # IDs and a time only: no clinical detail


def test_newest_first_and_reopening_moves_to_the_top_without_a_duplicate(client):
    other = add_patient(client, "Priya Nair")
    view(client, "pat_ravi")
    view(client, other)
    assert ids(client) == [other, "pat_ravi"]
    view(client, "pat_ravi")
    assert ids(client) == ["pat_ravi", other]
    view(client, "pat_ravi")
    assert ids(client) == ["pat_ravi", other]


def test_the_list_shows_at_most_the_newest_20(client):
    start = datetime(2026, 10, 20, 9)
    with SessionLocal() as db:
        for i in range(25):
            db.add(Patient(id=f"pat_r{i:02d}", mrn=f"MRN-R{i:02d}", name=f"Recent {i}", age=30, sex="Male"))
        db.flush()
        for i in range(25):
            db.add(RecentPatient(user_id=SENIOR, patient_id=f"pat_r{i:02d}", viewed_at=start + timedelta(minutes=i)))
        db.commit()
    assert ids(client) == [f"pat_r{i:02d}" for i in range(24, 4, -1)]


def test_each_person_sees_only_their_own_list(client):
    view(client, "pat_ravi")  # the senior doctor
    for other in (JUNIOR, NURSE, ADMIN):
        with acting_as(client, other):
            assert ids(client) == []
    with acting_as(client, NURSE):
        view(client, "pat_ravi")
        assert ids(client) == ["pat_ravi"]
    with acting_as(client, JUNIOR):
        assert ids(client) == []


@pytest.mark.parametrize("who", [SENIOR, JUNIOR, NURSE])
def test_each_clinical_role_records_and_reads_its_own_list(client, who):
    with acting_as(client, who):
        assert ids(client) == []
        assert view(client, "pat_ravi").status_code == 200
        assert ids(client) == ["pat_ravi"]


def test_a_patient_the_person_may_not_open_is_refused_and_not_recorded(client):
    response = view(client, "pat_no_such_patient")
    assert response.status_code == 403
    assert ids(client) == []
    with SessionLocal() as db:
        assert db.query(RecentPatient).count() == 0


def test_a_signed_in_person_cannot_read_or_write_another_persons_list(browser):
    nurse = browser()
    assert sign_in(nurse, NURSE).status_code == 200
    senior = browser()
    assert sign_in(senior, SENIOR).status_code == 200
    assert view(senior, "pat_ravi").status_code == 200
    # Naming the senior doctor in a header does not change who the session says is acting.
    assert nurse.get("/api/recent-patients", headers={"X-User-Id": SENIOR}).json()["patients"] == []
    assert view(nurse, "pat_ravi").status_code == 200
    with SessionLocal() as db:
        owners = sorted(row.user_id for row in db.query(RecentPatient))
    assert owners == sorted([NURSE, SENIOR])
    # A change without the app's own header is refused, as for every other write.
    assert nurse.post("/api/recent-patients/pat_ravi").status_code == 403


def test_signed_out_there_is_no_list(browser):
    page = browser()
    assert page.get("/api/recent-patients").status_code == 401
    assert view(page, "pat_ravi").status_code == 401


def test_the_demo_reset_clears_the_lists(client):
    view(client, "pat_ravi")
    with acting_as(client, ADMIN):
        assert client.post("/api/demo/reset?mode=rehearsal").status_code == 200
    assert ids(client) == []


@pytest.mark.parametrize("who", [ADMIN, SENIOR, JUNIOR, NURSE])
def test_the_reported_sequence_for_every_role_survives_refresh_and_sign_in_again(client, browser, who):
    """Ravi, then Priya, then Ramu: Ramu first. Reopening Priya moves her first. A new page load and signing out and
    in again give the same order, and another person's views never change it."""
    priya = add_patient(client, "priya pal")
    ramu = add_patient(client, "ramu")
    page = browser()
    assert sign_in(page, who).status_code == 200
    for patient_id in ("pat_ravi", priya):
        assert view(page, patient_id).status_code == 200
    assert ids(page) == [priya, "pat_ravi"]
    view(page, ramu)
    assert ids(page) == [ramu, priya, "pat_ravi"]
    view(page, priya)
    assert ids(page) == [priya, ramu, "pat_ravi"]
    view(page, "pat_ravi")
    view(page, "pat_ravi")
    assert ids(page) == ["pat_ravi", priya, ramu]  # reopened twice: first once, no duplicate
    # Someone else opening Ramu does not touch this list.
    other = browser()
    assert sign_in(other, SENIOR if who != SENIOR else NURSE).status_code == 200
    view(other, ramu)
    assert ids(page) == ["pat_ravi", priya, ramu]
    # A new page load in the same browser, then signing out and in again: the same order.
    assert ids(page) == ["pat_ravi", priya, ramu]
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert page.get("/api/recent-patients").status_code == 401
    assert sign_in(page, who).status_code == 200
    assert ids(page) == ["pat_ravi", priya, ramu]
