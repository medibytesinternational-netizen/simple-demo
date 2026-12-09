"""SEC-12 (request body limit), SEC-14 (security headers), SEC-16 (API docs off) and SEC-20 (narrow CORS).
Every test runs on the isolated temporary database and uploads folder conftest sets up."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main
from app.integrations.medibytes_transcription import MAX_AUDIO_BYTES
from app.main import app

from .helpers import NO_SESSION, snapshot, text_pdf

DEV = "http://localhost:5173"
PACK = "/api/credits/packs"


# ---------- SEC-12: body size ----------

def test_limit_leaves_room_for_the_largest_upload_only():
    assert MAX_AUDIO_BYTES < main.MAX_BODY_BYTES <= MAX_AUDIO_BYTES + 1024 * 1024


@pytest.fixture()
def small_limit(monkeypatch):
    monkeypatch.setattr(main, "MAX_BODY_BYTES", 1000)


def test_declared_oversize_upload_is_refused_and_changes_nothing(client, small_limit):
    before = snapshot()
    response = client.post("/api/documents/upload", files={"file": ("lab.pdf", b"%PDF" + b"0" * 2000, "application/pdf")})
    assert response.status_code == 413, response.text
    assert snapshot() == before


def test_streamed_oversize_body_is_refused_and_changes_nothing(client, small_limit):
    # No Content-Length: the limit is counted while the body arrives.
    chunks = (b" " * 500 for _ in range(5))
    before = snapshot()
    response = client.post(PACK, content=chunks, headers={"Content-Type": "application/json"})
    assert "content-length" not in {k.lower() for k in response.request.headers}
    assert response.status_code == 413, response.text
    assert snapshot() == before


def test_body_under_the_limit_still_works(client):
    response = client.post("/api/documents/upload", files={"file": ("lab.pdf", text_pdf(["Hb 13 g/dL"]), "application/pdf")})
    assert response.status_code == 200, response.text


def test_per_route_document_limit_still_applies(client):
    response = client.post("/api/documents/upload", files={"file": ("big.pdf", b"%PDF" + b"0" * (12 * 1024 * 1024), "application/pdf")})
    assert response.status_code == 400


# ---------- SEC-14: security headers ----------

def _has_security_headers(response) -> None:
    for name, value in main.SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, name


@pytest.mark.parametrize("path", ["/api/health", "/api/meta", "/api/no-such-route"])
def test_security_headers_on_api_responses(client, path):
    _has_security_headers(client.get(path))


def test_security_headers_on_refusals(client):
    raw = TestClient(app)
    _has_security_headers(raw.post(PACK, json={"size": 15000}))  # SEC-08 refusal (403)
    _has_security_headers(client.get("/api/meta", headers=NO_SESSION))  # sign-in refusal (401)


def test_document_route_keeps_a_single_nosniff(client):
    seed = next(d for d in client.get("/api/documents").json()["documents"] if d["mime"] == "image/svg+xml")
    served = client.get(f"/api/documents/{seed['id']}/image")
    assert served.headers.get_list("x-content-type-options") == ["nosniff"]


# ---------- SEC-16: API docs ----------

@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_are_not_served_by_default(client, path):
    response = client.get(path)
    assert response.status_code == 404 or "swagger" not in response.text.lower() and '"openapi"' not in response.text


def test_schema_is_still_available_to_code():
    assert "/api/health" in app.openapi()["paths"]  # contract_check.py uses this


# ---------- SEC-20: CORS ----------

def _preflight(headers: str, method: str = "POST"):
    return TestClient(app).options(PACK, headers={
        "Origin": DEV, "Access-Control-Request-Method": method, "Access-Control-Request-Headers": headers,
    })


def test_preflight_for_the_headers_the_app_sends_is_approved():
    assert _preflight("content-type, x-medibytes-client, x-patient-id").status_code == 200
    # SEC-01: the app no longer sends X-User-Id, so it is not an allowed header.
    assert _preflight("content-type, x-user-id").status_code == 400


@pytest.mark.parametrize("headers, method", [("x-anything-else", "POST"), ("content-type", "TRACE")])
def test_preflight_for_other_headers_or_methods_is_refused(headers, method):
    response = _preflight(headers, method)
    assert response.status_code == 400
