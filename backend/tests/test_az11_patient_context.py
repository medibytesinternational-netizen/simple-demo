"""Authorization AZ-11: a patient page shows only the patient in its URL, whichever patient X-Patient-Id names.

Before the fix the patient came from the URL but the visit (and so the state built on it) from the header, so
one page could mix two patients when they disagreed.
"""

from __future__ import annotations

import pytest

from .helpers import ADMIN, user

RAVI = "pat_ravi"


@pytest.fixture()
def priya(client):
    """A second registered patient with her own visit."""
    made = client.post("/api/patients", headers=user(ADMIN),
                       json={"name": "Priya Nair", "age": 34, "sex": "Female", "allergies": ["Penicillin - rash"]})
    assert made.status_code == 200, made.text
    return made.json()["patient"]["id"], made.json()["encounter"]["id"]


@pytest.mark.parametrize("path", ["/api/patients/{id}", "/api/patients/{id}/state"])
def test_the_url_patient_decides_the_visit_whatever_the_header_says(client, priya, path):
    patient_id, encounter_id = priya
    url = path.format(id=patient_id)
    matching = client.get(url, headers={"X-Patient-Id": patient_id})
    mismatched = client.get(url, headers={"X-Patient-Id": RAVI})
    assert matching.status_code == mismatched.status_code == 200
    assert mismatched.json() == matching.json()  # the header no longer changes the answer
    state = matching.json()["state"] if path.endswith("{id}") else matching.json()
    assert state["encounter"]["id"] == encounter_id
    assert state["patient"]["id"] == patient_id


@pytest.mark.parametrize("path", ["/api/patients/{id}", "/api/patients/{id}/state"])
def test_a_matching_header_answers_as_before(client, path):
    url = path.format(id=RAVI)
    with_header = client.get(url, headers={"X-Patient-Id": RAVI})
    without = client.get(url)  # the demo default is Ravi too
    assert with_header.status_code == without.status_code == 200
    assert with_header.json() == without.json()
    state = with_header.json()["state"] if path.endswith("{id}") else with_header.json()
    assert state["encounter"]["id"] == "enc_ipd_1"


def test_an_unregistered_url_patient_is_still_refused(client):
    assert client.get("/api/patients/pat_nobody/state", headers={"X-Patient-Id": RAVI}).status_code == 403  # the patient gate
