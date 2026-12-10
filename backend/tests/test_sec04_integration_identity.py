"""SEC-04: the hospital system link must prove itself with a secret key, and what it writes is
attributed to the server-side identity, never to a name chosen in the request body.

Uses the test-only key and feed name that conftest configures; no real key, service or data.
"""

from __future__ import annotations

import inspect
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import config
from app.db import SessionLocal, utcnow
from app.integrations import pull
from app.main import app
from app.models import Alert, AuditEntry, Patient, TimelineEvent
from app.models_ext.s17_integration import IntegrationSync, OutboundMessage

from .helpers import CLIENT_HEADERS, SYSTEM_HEADERS, TEST_INTEGRATION_KEY, TEST_INTEGRATION_KEY_SHA256, api_routes, as_user

FEED = "demo-hms"
LINK_AUTHOR = "Hospital system link (FHIR)"
MR = {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "MR"}]}
INGEST = "/api/ingest/fhir"
RETRY = "/api/integrations/outbox/retry"


# ---------------------------------------------------------------- helpers
def _mrn(patient_id: str = "pat_ravi") -> str:
    with SessionLocal() as db:
        return db.get(Patient, patient_id).mrn


def _lab(rid: str, value: float = 7.9, flag: str = "HH", version: str = "1") -> dict:
    return {
        "resourceType": "Observation", "id": rid, "meta": {"versionId": version}, "status": "final",
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                  "code": "laboratory"}]}],
        "code": {"text": "Potassium"}, "subject": {"reference": "Patient/hp1"},
        "effectiveDateTime": "2026-10-20T10:00:00Z", "valueQuantity": {"value": value, "unit": "mmol/L"},
        "interpretation": [{"coding": [{"code": flag}]}],
    }


def _body(*resources: dict, system: str = FEED) -> dict:
    patient = {"resourceType": "Patient", "id": "hp1", "identifier": [{"type": MR, "value": _mrn()}]}
    return {"system": system, "bundle": {"resourceType": "Bundle", "type": "collection",
                                         "entry": [{"resource": patient}, *({"resource": r} for r in resources)]}}


def _snapshot() -> dict:
    """Everything an ingest can write: events, alerts, audit, sync rows and the patient's lists."""
    with SessionLocal() as db:
        ravi = db.get(Patient, "pat_ravi")
        return {
            "events": db.scalar(select(func.count()).select_from(TimelineEvent)),
            "alerts": db.scalar(select(func.count()).select_from(Alert)),
            "audit": db.scalar(select(func.count()).select_from(AuditEntry)),
            "syncs": db.scalar(select(func.count()).select_from(IntegrationSync)),
            "allergies": list(ravi.allergies or []),
            "problems": list(ravi.problems or []),
            "outbox": sorted((m.id, m.status) for m in db.scalars(select(OutboundMessage))),
        }


def _headers(**changes: str | None) -> dict:
    headers = dict(SYSTEM_HEADERS)
    for name, value in changes.items():
        if name == "user_id":  # a person's signed-in session (SEC-01) must not help a system request
            headers.update(as_user(value))
            continue
        header = {"system_id": "X-System-Id", "system_key": "X-System-Key"}[name]
        if value is None:
            headers.pop(header, None)
        else:
            headers[header] = value
    return headers


@pytest.fixture()
def unconfigured(monkeypatch):
    """No key hash configured: the link must be refused outright, with no demo bypass."""
    monkeypatch.setattr(config, "settings", replace(config.settings, integration_key_sha256=""))


# ---------------------------------------------------------------- authentication
@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_missing_key_is_401_and_writes_nothing(client, route):
    before = _snapshot()
    response = client.post(route, json=_body(_lab("k1")), headers=_headers(system_key=None))
    assert response.status_code == 401
    assert _snapshot() == before


@pytest.mark.parametrize(
    "key",
    [
        "wrong-key",
        TEST_INTEGRATION_KEY.upper(),
        TEST_INTEGRATION_KEY + " ",
        TEST_INTEGRATION_KEY[:-1],
        TEST_INTEGRATION_KEY_SHA256,  # the stored hash is not itself a key
        "",
    ],
)
@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_wrong_key_is_401_and_writes_nothing(client, route, key):
    before = _snapshot()
    response = client.post(route, json=_body(_lab("k2")), headers=_headers(system_key=key))
    assert response.status_code == 401
    assert _snapshot() == before


def test_correct_key_is_accepted(client):
    response = client.post(INGEST, json=_body(_lab("k3")), headers=SYSTEM_HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["created"] == 1


@pytest.mark.parametrize("system_id", ["sys_other", "", "SYS_HMS", "u_meera"])
@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_unknown_system_id_is_403_even_with_the_key(client, route, system_id):
    before = _snapshot()
    response = client.post(route, json=_body(_lab("k4")), headers=_headers(system_id=system_id))
    assert response.status_code == 403
    assert _snapshot() == before


@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_key_without_system_id_is_403(client, route):
    before = _snapshot()
    assert client.post(route, json=_body(_lab("k5")), headers=_headers(system_id=None)).status_code == 403
    assert _snapshot() == before


@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_not_configured_refuses_every_request_even_with_the_key(client, unconfigured, route):
    before = _snapshot()
    response = client.post(route, json=_body(_lab("k6")), headers=SYSTEM_HEADERS)
    assert response.status_code == 403
    assert "not configured" in response.json()["detail"]
    assert _snapshot() == before


@pytest.mark.parametrize("bad_hash", ["abc", "not-a-hash", TEST_INTEGRATION_KEY, TEST_INTEGRATION_KEY_SHA256[:-1]])
def test_malformed_configured_hash_fails_closed(client, monkeypatch, bad_hash):
    monkeypatch.setattr(config, "settings", replace(config.settings, integration_key_sha256=bad_hash))
    before = _snapshot()
    response = client.post(INGEST, json=_body(_lab("k7")), headers=_headers(system_key=bad_hash))
    assert response.status_code == 403
    assert _snapshot() == before


def test_a_person_header_neither_authenticates_nor_overrides_the_link(client):
    # A nurse header with the system id but no key: still refused.
    before = _snapshot()
    assert client.post(INGEST, json=_body(_lab("k8")), headers=_headers(user_id="u_anita", system_key=None)).status_code == 401
    # The admin header and the key, but no system id: refused.
    assert client.post(INGEST, json=_body(_lab("k8")), headers=_headers(user_id="u_meera", system_id=None)).status_code == 403
    assert _snapshot() == before
    # A nurse header plus valid system credentials: accepted, attributed to the link, not the nurse.
    response = client.post(INGEST, json=_body(_lab("k8")), headers=_headers(user_id="u_anita"))
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        event = db.get(TimelineEvent, response.json()["details"][0]["event_id"])
        assert (event.author_name, event.approved_by) == (LINK_AUTHOR, LINK_AUTHOR)


# ---------------------------------------------------------------- feed-name allowlist
@pytest.mark.parametrize("system", ["Apollo Reference Lab", "DEMO-HMS", "demo-hms-2", "demo", "demo-hms,other"])
def test_a_feed_name_not_in_the_allowlist_is_403_and_writes_nothing(client, system):
    before = _snapshot()
    response = client.post(INGEST, json=_body(_lab("k9"), system=system), headers=SYSTEM_HEADERS)
    assert response.status_code == 403
    assert _snapshot() == before


def test_an_empty_allowlist_refuses_every_ingest(client, monkeypatch):
    monkeypatch.setattr(config, "settings", replace(config.settings, integration_systems=()))
    before = _snapshot()
    assert client.post(INGEST, json=_body(_lab("k10")), headers=SYSTEM_HEADERS).status_code == 403
    assert _snapshot() == before


# ---------------------------------------------------------------- outbox retry
def _failed_message() -> str:
    with SessionLocal() as db:
        message = OutboundMessage(id="out_sec04", resource_type="ServiceRequest", payload={}, status="failed",
                                  attempts=3, last_error="down", patient_id="pat_ravi", created_at=utcnow())
        db.add(message)
        db.commit()
        return message.id


def _status(message_id: str) -> str:
    with SessionLocal() as db:
        return db.get(OutboundMessage, message_id).status


def test_outbox_retry_needs_the_key(client):
    message_id = _failed_message()
    for headers, expected in [({}, 403), (_headers(system_key=None), 401), (_headers(system_key="nope"), 401),
                              (_headers(system_id="sys_other"), 403)]:
        assert client.post(RETRY, headers=headers).status_code == expected
        assert _status(message_id) == "failed"
    response = client.post(RETRY, headers=SYSTEM_HEADERS)
    assert response.status_code == 200
    assert response.json()["requeued"] >= 1
    assert _status(message_id) == "queued"


@pytest.mark.parametrize("route", [INGEST, RETRY])
def test_the_link_is_accepted_without_a_session(client, route):
    """The hospital system holds the key but never a session cookie. The other tests here run signed in,
    which hid that the session check refused RETRY before the key was ever looked at."""
    link = TestClient(app, headers=CLIENT_HEADERS)  # no cookie
    assert link.post(route, json=_body(_lab("s1")), headers=SYSTEM_HEADERS).status_code == 200
    # Skipping the session check does not skip the key check.
    assert link.post(route, json=_body(_lab("s2")), headers=_headers(system_key=None)).status_code == 401


# ---------------------------------------------------------------- audit identity
def test_author_approver_and_audit_come_from_the_server_identity(client):
    response = client.post(INGEST, json=_body(_lab("a1")), headers=SYSTEM_HEADERS)
    assert response.status_code == 200, response.text
    event_id = response.json()["details"][0]["event_id"]
    with SessionLocal() as db:
        event = db.get(TimelineEvent, event_id)
        assert (event.author_name, event.approved_by, event.author_type) == (LINK_AUTHOR, LINK_AUTHOR, "system")
        # The feed name stays the source and external-id prefix, so duplicate detection still matches.
        assert event.source == f"fhir:{FEED}"
        assert event.payload["external_id"] == f"{FEED}:Observation/a1"
        entries = list(db.scalars(select(AuditEntry).where(AuditEntry.action.in_(["fhir_event_ingested", "fhir_ingest"]))))
    assert {entry.action for entry in entries} == {"fhir_event_ingested", "fhir_ingest"}
    for entry in entries:
        assert entry.actor_type == "system"
        assert entry.actor_name == LINK_AUTHOR
        assert entry.meta["actor_id"] == "sys_hms"
        assert entry.meta["feed"] == FEED


def test_the_same_resource_sent_twice_is_still_skipped(client):
    first = client.post(INGEST, json=_body(_lab("d1")), headers=SYSTEM_HEADERS).json()
    second = client.post(INGEST, json=_body(_lab("d1")), headers=SYSTEM_HEADERS).json()
    assert (first["created"], second["created"], second["skipped"]) == (1, 0, 1)


def test_the_pull_command_uses_the_server_identity_without_key_or_allowlist(client, unconfigured, monkeypatch):
    # Operator-run server-side: no HTTP key, and the HTTP feed allowlist does not apply.
    monkeypatch.setattr(config, "settings", replace(config.settings, integration_key_sha256="", integration_systems=()))
    mrn = _mrn()

    def fetch(url: str) -> dict:
        if "/Patient?" in url:
            return {"entry": [{"resource": {"resourceType": "Patient", "id": "hp1",
                                            "identifier": [{"type": MR, "value": mrn}]}}]}
        if "/Observation?" in url:
            return {"entry": [{"resource": _lab("p1", value=4.2, flag="N")}]}
        return {"entry": []}

    with SessionLocal() as db:
        result = pull.pull(db, "http://127.0.0.1:9/fhir", mrn, "lab-server", fetch=fetch)
        db.commit()
    assert result["created"] == 1
    with SessionLocal() as db:
        event = db.get(TimelineEvent, result["details"][0]["event_id"])
        assert event.source == "fhir:lab-server"
        assert (event.author_name, event.approved_by) == (LINK_AUTHOR, LINK_AUTHOR)
        audit = db.scalars(select(AuditEntry).where(AuditEntry.action == "fhir_ingest")).all()
    assert audit and all(entry.meta["actor_id"] == "sys_hms" and entry.actor_name == LINK_AUTHOR for entry in audit)


# ---------------------------------------------------------------- every route behind `ingest`
def _ingest_routes() -> list:
    """Routes whose dependencies include require("ingest"), found by inspecting the closures."""
    found = []
    for path, route in api_routes(app):
        stack = list(route.dependant.dependencies)
        while stack:
            dependency = stack.pop()
            call = dependency.call
            if call is not None and getattr(call, "__qualname__", "") == "require.<locals>.check":
                if inspect.getclosurevars(call).nonlocals.get("action") == "ingest":
                    found.append((path, route))
                    break
            stack.extend(dependency.dependencies)
    return found


def test_every_ingest_route_is_known_and_key_protected(client):
    routes = _ingest_routes()
    assert {path for path, _route in routes} == {INGEST, RETRY}
    for path, route in routes:
        for method in route.methods:
            before = _snapshot()
            assert client.request(method, path, json=_body(_lab("r1"))).status_code == 403
            assert client.request(method, path, json=_body(_lab("r1")),
                                  headers={"X-System-Id": "sys_hms"}).status_code == 401
            assert client.request(method, path, json=_body(_lab("r1")),
                                  headers=_headers(system_key="wrong")).status_code == 401
            assert _snapshot() == before, path
