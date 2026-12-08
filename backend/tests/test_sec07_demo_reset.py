"""SEC-07: the destructive demo reset (and demo status) answer only in demo mode, and only with an explicit
JSON confirmation. Every test runs on the isolated temporary database conftest sets up."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from app import config

from .helpers import RESET_CONFIRM, snapshot

MODES = ["start", "rehearsal"]


@pytest.fixture()
def marked(client):
    """A rehearsal record plus a patient a reset would remove, so an unwanted reset is visible."""
    response = client.post("/api/patients", json={"name": "Asha Test", "age": 40, "sex": "Female", "no_known_allergies": True})
    assert response.status_code == 200, response.text
    return client


@pytest.fixture()
def demo_off(monkeypatch):
    monkeypatch.setattr(config, "settings", replace(config.settings, demo_mode=False))


# ---------- demo mode off ----------

@pytest.mark.parametrize("mode", MODES)
def test_reset_is_404_and_changes_nothing_when_demo_mode_is_off(marked, demo_off, mode):
    before = snapshot()
    credits_before = marked.get("/api/credits").json()["balance"]
    response = marked.post(f"/api/demo/reset?mode={mode}", json=RESET_CONFIRM)
    assert response.status_code == 404
    assert snapshot() == before
    assert marked.get("/api/credits").json()["balance"] == credits_before


def test_reset_without_a_body_is_also_404_when_demo_mode_is_off(marked, demo_off):
    before = snapshot()
    assert marked.post("/api/demo/reset").status_code == 404
    assert snapshot() == before


def test_status_is_404_when_demo_mode_is_off(client, demo_off):
    assert client.get("/api/demo/status").status_code == 404


@pytest.mark.parametrize("value", [None, "", "0", "false", "no", "off", "garbage", "2", "enabled", " 1 "])
def test_missing_or_unrecognised_setting_is_off(value):
    assert config._bool(value) is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_only_explicit_values_turn_demo_mode_on(value):
    assert config._bool(value) is True


# ---------- demo mode on ----------

def test_status_works_when_demo_mode_is_on(client):
    assert client.get("/api/demo/status").status_code == 200


@pytest.mark.parametrize("mode", MODES)
def test_reset_with_the_confirmation_works_as_before(marked, mode):
    response = marked.post(f"/api/demo/reset?mode={mode}", json=RESET_CONFIRM)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "mode": mode}
    names = [p["name"] for p in marked.get("/api/patients").json()["patients"]]
    assert "Asha Test" not in names


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"json": {}},
        {"json": {"confirm": "reset"}},
        {"json": {"confirm": "yes"}},
        {"json": {"confirm": True}},
        {"content": '{"confirm":"RESET"}', "headers": {"Content-Type": "text/plain"}},
        {"data": {"confirm": "RESET"}},
    ],
    ids=["no-body", "empty", "lowercase", "wrong-word", "boolean", "text-plain", "form"],
)
def test_reset_without_a_valid_json_confirmation_is_refused(marked, kwargs):
    before = snapshot()
    response = marked.post("/api/demo/reset?mode=start", **kwargs)
    assert response.status_code == 422, response.text
    assert snapshot() == before


def test_unknown_mode_is_refused(marked):
    before = snapshot()
    assert marked.post("/api/demo/reset?mode=wipe", json=RESET_CONFIRM).status_code == 422
    assert snapshot() == before


def test_successful_reset_is_logged_without_secrets(client, caplog):
    with caplog.at_level(logging.WARNING, logger="medibytes.demo"):
        assert client.post("/api/demo/reset?mode=start", json=RESET_CONFIRM).status_code == 200
    records = [r for r in caplog.records if r.name == "medibytes.demo"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "mode=start" in message and "user=u_meera" in message and "at=" in message
    assert "RESET" not in message and "key" not in message.lower() and "token" not in message.lower()


def test_refused_reset_is_not_logged(client, caplog):
    with caplog.at_level(logging.WARNING, logger="medibytes.demo"):
        client.post("/api/demo/reset?mode=start", json={"confirm": "no"})
    assert not [r for r in caplog.records if r.name == "medibytes.demo"]
