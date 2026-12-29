"""Test harness: a temporary database, cached mode, and one app instance per session.

The environment is set before the app is imported because app.config reads it once.
"""

from __future__ import annotations

import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="medibytes-test-")
_test_database_url = os.environ.get("TEST_DATABASE_URL")
if _test_database_url:
    if not _test_database_url.startswith(("sqlite://", "postgresql://", "postgresql+psycopg://")):
        raise RuntimeError("TEST_DATABASE_URL must point to SQLite or PostgreSQL")
    os.environ["DATABASE_URL"] = _test_database_url
else:
    os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
# Optional: run the app as a non-owner login (see app/db_roles.py) and migrate as the owner. Always set, so the owner
# login in a developer's own .env can never be picked up and a test never writes to their real database.
os.environ["MIGRATION_DATABASE_URL"] = os.environ.get("TEST_MIGRATION_DATABASE_URL", "")
# Uploads, signed notes and intake files go to the temporary folder too, never the real uploads/.
os.environ["UPLOADS_DIR"] = f"{_tmp}/uploads"
os.environ["LLM_MODE"] = "cached"
os.environ["OPENAI_API_KEY"] = ""
os.environ["MEDIBYTES_BACKGROUND"] = "0"
# Scenario clock: tests are written against the fixed demo time.
os.environ["MEDIBYTES_CLOCK"] = "demo"
os.environ["CLINICAL_PG_SCHEMA"] = os.environ.get("TEST_CLINICAL_SCHEMA", "0")
# A test-only system-link secret. Never use a real secret value here.
os.environ["SYSTEM_LINK_SECRET"] = "test-system-secret-ci"
# Test mode: tests name the acting user with X-User-Id (helpers.user / acting_as) instead of signing in.
os.environ["MEDIBYTES_ENV"] = "test"
os.environ["SESSION_SECRET"] = "test-session-secret-ci"
# The reset-code tests are about the code itself, for people with no second factor; the rule that refuses an Admin
# such a code is on by default and has its own tests (test_reset_code_takeover.py).
os.environ["RESET_CODE_REQUIRES_SECOND_FACTOR"] = "0"
os.environ.pop("OPENAI_BASE_URL", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import identity  # noqa: E402

from .helpers import ADMIN, SENIOR  # noqa: E402


@pytest.fixture(scope="session")
def _client():
    with TestClient(app) as client:
        if identity.clinical_mode():
            # Clinical mode has no default patient (AZ-12): the tests act as a browser with Ravi open.
            # test_az12_no_patient_selected removes the header to test the request that names none.
            client.headers["X-Patient-Id"] = identity.DEFAULT_PATIENT_ID
        yield client


def _reset(client, mode: str):
    """Reset as the Admin (the only role that may), then act as the senior doctor, who holds most
    clinical actions. Tests switch with ``headers=`` or ``helpers.acting_as`` for other roles."""
    client.headers["X-User-Id"] = ADMIN
    assert client.post(f"/api/demo/reset?mode={mode}").status_code == 200
    client.headers["X-User-Id"] = SENIOR
    return client


@pytest.fixture()
def client(_client):
    """Client reset to the full rehearsal data before every test, acting as the senior doctor."""
    return _reset(_client, "rehearsal")


@pytest.fixture()
def fresh(_client):
    """Client reset to the empty record (demographics and allergy only), acting as the senior doctor."""
    return _reset(_client, "start")
