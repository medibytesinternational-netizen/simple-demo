"""SEC-08: state-changing requests need X-MediBytes-Client: web and, when the browser sends an Origin, an
allowed origin. CORS sits outside the check, so allowed origins can read refusals and others read nothing.
Every test runs on the isolated temporary database conftest sets up; refused requests change nothing."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import DEV_ORIGINS, _allowed_origins
from app.main import app

from .helpers import CLIENT_HEADERS, NO_SESSION, SYSTEM_HEADERS, as_user, snapshot
from .test_sec04_integration_identity import INGEST, _body, _lab

WEB = CLIENT_HEADERS
DEV = "http://localhost:5173"
EVIL = "https://evil.example"
PACK = "/api/credits/packs"
ACAO = "access-control-allow-origin"


@pytest.fixture()
def raw(client):
    """A client with only the signed-in user's cookie, which a browser attaches even to a cross-site
    request (the CSRF case), and no other default headers; same app and temp DB."""
    return TestClient(app, headers=as_user("u_meera"))


def _refused(response) -> None:
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": "Cross-site request refused"}


# ---------- the custom header ----------

@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("post", "/api/tasks/escalations/run", {}),
        ("post", PACK, {"json": {"size": 15000}}),
        ("post", PACK, {"content": b'{"size": 15000}'}),  # no Content-Type: a Blob body or sendBeacon
        ("post", PACK, {"content": '{"size": 15000}', "headers": {"Content-Type": "text/plain"}}),
        ("post", "/api/patients", {"data": {"name": "Form Post", "age": "40", "sex": "Male"}}),
        ("post", "/api/documents/upload", {"files": {"file": ("x.html", b"<script>1</script>", "text/html")}}),
        ("patch", "/api/tasks/any", {"json": {"status": "acknowledged"}}),
        ("put", "/api/tasks/any", {"json": {}}),
        ("delete", "/api/tasks/any", {}),
    ],
    ids=["no-body", "json", "no-content-type", "text-plain", "form", "multipart", "patch", "put", "delete"],
)
def test_state_change_without_the_header_is_refused(raw, method, path, kwargs):
    before = snapshot()
    _refused(getattr(raw, method)(path, **kwargs))
    assert snapshot() == before


def test_wrong_header_value_is_refused(raw):
    before = snapshot()
    _refused(raw.post(PACK, json={"size": 15000}, headers={"X-MediBytes-Client": "other"}))
    assert snapshot() == before


def test_header_and_no_origin_is_accepted(raw):
    # Scripts, tests and server-to-server callers send no Origin.
    assert raw.post(PACK, json={"size": 15000}, headers=WEB).status_code == 200


# ---------- the Origin ----------

@pytest.mark.parametrize("origin", [EVIL, "https://localhost:5173", "http://localhost:5174", "null", "http://LOCALHOST:5173"])
def test_origin_not_allowed_is_refused_even_with_the_header(raw, origin):
    before = snapshot()
    response = raw.post(PACK, json={"size": 15000}, headers={**WEB, "Origin": origin})
    _refused(response)
    assert ACAO not in response.headers  # the refusing page cannot read it
    assert snapshot() == before


@pytest.mark.parametrize("origin", DEV_ORIGINS)
def test_allowed_origin_with_the_header_is_accepted_and_can_read(raw, origin):
    response = raw.post(PACK, json={"size": 15000}, headers={**WEB, "Origin": origin})
    assert response.status_code == 200
    assert response.headers[ACAO] == origin


def test_allowed_origin_can_read_its_own_refusal(raw):
    before = snapshot()
    response = raw.post(PACK, json={"size": 15000}, headers={"Origin": DEV})
    _refused(response)
    assert response.headers[ACAO] == DEV
    assert snapshot() == before


def test_reads_are_not_refused_but_a_foreign_origin_cannot_read_them(raw):
    response = raw.get("/api/credits", headers={"Origin": EVIL})
    assert response.status_code == 200
    assert ACAO not in response.headers


def test_identity_error_is_readable_by_an_allowed_origin(raw):
    # CORS is now the outermost layer, so the identity middleware's 401 (no session) carries CORS headers too.
    response = raw.get("/api/meta", headers={**NO_SESSION, "Origin": DEV})
    assert response.status_code == 401
    assert response.headers[ACAO] == DEV


# ---------- CORS preflight ----------

def _preflight(raw, origin):
    return raw.options(PACK, headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-medibytes-client, content-type",
    })


def test_preflight_from_an_allowed_origin_is_approved(raw):
    response = _preflight(raw, DEV)
    assert response.status_code == 200
    assert response.headers[ACAO] == DEV


def test_preflight_from_a_foreign_origin_is_refused(raw):
    response = _preflight(raw, EVIL)
    assert response.status_code == 400
    assert ACAO not in response.headers


# ---------- configured (production) origins ----------

@pytest.fixture()
def production(monkeypatch):
    monkeypatch.setattr(config, "settings", replace(config.settings, allowed_origins=("https://app.example",)))


def test_configured_origin_is_matched_in_full(raw, production):
    before = snapshot()
    for origin in ("http://app.example", "https://app.example:8443", "https://other.example", DEV):
        _refused(raw.post(PACK, json={"size": 15000}, headers={**WEB, "Origin": origin}))
    assert snapshot() == before
    assert raw.post(PACK, json={"size": 15000}, headers={**WEB, "Origin": "https://app.example"}).status_code == 200


def test_unset_or_empty_means_development_origins():
    for raw_value in (None, "", "  "):
        assert _allowed_origins(raw_value) == DEV_ORIGINS
    assert _allowed_origins(" , ") == ()  # set (not blank) but holds nothing valid: fail closed


def test_configured_origins_are_normalised():
    value = "HTTPS://App.Example/, http://b.example:80, https://c.example:443, http://d.example:8080, https://app.example"
    assert _allowed_origins(value) == ("https://app.example", "http://b.example", "https://c.example", "http://d.example:8080")


def test_invalid_configured_origins_are_dropped_with_a_warning_and_never_fall_back(caplog):
    bad = ["*", "null", "app.example", "ftp://app.example", "https://app.example/path", "https://app.example?x=1",
           "https://app.example#f", "https://user@app.example", "https://app.example:99999"]
    with caplog.at_level(logging.WARNING, logger="medibytes.config"):
        assert _allowed_origins(",".join(bad)) == ()
        assert _allowed_origins(",".join(bad + ["https://ok.example"])) == ("https://ok.example",)
    assert len([r for r in caplog.records if r.name == "medibytes.config"]) == 2 * len(bad)


# ---------- integration (no exemption for the system key) ----------

def test_integration_request_without_the_client_header_is_refused(raw):
    before = snapshot()
    _refused(raw.post(INGEST, json=_body(_lab("csrf1")), headers=SYSTEM_HEADERS))
    _refused(raw.post("/api/integrations/outbox/retry", headers=SYSTEM_HEADERS))
    assert snapshot() == before


def test_integration_request_with_the_client_header_still_works(raw):
    assert raw.post(INGEST, json=_body(_lab("csrf2")), headers={**SYSTEM_HEADERS, **WEB}).status_code == 200


def test_client_header_does_not_replace_the_system_key(raw):
    before = snapshot()
    assert raw.post(INGEST, json=_body(_lab("csrf3")), headers={"X-System-Id": "sys_hms", **WEB}).status_code == 401
    assert snapshot() == before
