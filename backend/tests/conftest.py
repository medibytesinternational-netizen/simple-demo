"""Test harness: a temporary database, cached mode, and one app instance per session.

The environment is set before the app is imported because app.config reads it once.
"""

from __future__ import annotations

import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="medibytes-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
# Uploads, signed notes and intake files go to the temporary folder too, never the real uploads/.
os.environ["UPLOADS_DIR"] = f"{_tmp}/uploads"
os.environ["LLM_MODE"] = "cached"
os.environ["OPENAI_API_KEY"] = ""
os.environ["MEDIBYTES_BACKGROUND"] = "0"
# Scenario clock: tests are written against the fixed demo time.
os.environ["MEDIBYTES_CLOCK"] = "demo"
os.environ.pop("OPENAI_BASE_URL", None)
# Demo reset and status answer only in demo mode (SEC-07); every fixture below resets the demo.
os.environ["MEDIBYTES_DEMO"] = "1"
# Development origins only (SEC-08), whatever the local .env says.
os.environ["MEDIBYTES_ALLOWED_ORIGINS"] = ""
# Hospital system link (SEC-04): a test-only key hash and feed name, never the real .env values.
from .helpers import CLIENT_HEADERS, RESET_CONFIRM, TEST_INTEGRATION_KEY_SHA256, TEST_INTEGRATION_SYSTEMS  # noqa: E402

os.environ["MEDIBYTES_INTEGRATION_KEY_SHA256"] = TEST_INTEGRATION_KEY_SHA256
os.environ["MEDIBYTES_INTEGRATION_SYSTEMS"] = TEST_INTEGRATION_SYSTEMS

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def _client():
    with TestClient(app, headers=CLIENT_HEADERS) as client:
        yield client


@pytest.fixture()
def client(_client):
    """Client reset to the full rehearsal data before every test."""
    assert _client.post("/api/demo/reset?mode=rehearsal", json=RESET_CONFIRM).status_code == 200
    return _client


@pytest.fixture()
def fresh(_client):
    """Client reset to the empty record (demographics and allergy only)."""
    assert _client.post("/api/demo/reset?mode=start", json=RESET_CONFIRM).status_code == 200
    return _client
