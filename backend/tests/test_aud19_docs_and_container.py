"""AUD-19: the API documentation is not public in production, and the container does not serve as root."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from .helpers import PRODUCTION_SECURITY_ENV

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent

PROBE = """
import json
from fastapi.testclient import TestClient
import app.main as m
c = TestClient(m.app)
print(json.dumps({"urls": [m.app.docs_url, m.app.redoc_url, m.app.openapi_url],
                  "is_docs": [("swagger" in r.text.lower() or "redoc" in r.text.lower() or '"openapi"' in r.text)
                              for r in (c.get(p) for p in ("/docs", "/redoc", "/openapi.json"))]}))
"""


def _probe(tmp_path, **env_values):
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL", "DEMO_SQLITE_OK", "MEDIBYTES_ENV")}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/p.db", CLINICAL_PG_SCHEMA="0", UPLOADS_DIR=str(tmp_path / "uploads"))
    env.update(env_values)
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_production_serves_no_api_documentation(tmp_path):
    seen = _probe(tmp_path, MEDIBYTES_ENV="production", SESSION_SECRET="s" * 40, SYSTEM_LINK_SECRET="t" * 40, DEMO_SQLITE_OK="1",
                  **PRODUCTION_SECURITY_ENV)
    assert seen["urls"] == [None, None, None]
    assert seen["is_docs"] == [False, False, False]  # the page may answer (the app's own front page), but not with the docs


@pytest.mark.parametrize("env", ["", "development"])
def test_development_keeps_the_documentation(tmp_path, env):
    seen = _probe(tmp_path, MEDIBYTES_ENV=env)
    assert seen["urls"] == ["/docs", "/redoc", "/openapi.json"]
    assert seen["is_docs"] == [True, True, True]


# ---- the container ------------------------------------------------------------------------------
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
ENTRYPOINT = ROOT / "docker-entrypoint.sh"


def test_the_image_creates_an_unprivileged_user_and_owns_the_app_folder_with_it():
    assert re.search(r"useradd|adduser", DOCKERFILE)
    assert re.search(r"chown\s+-R\s+\w+:\w+\s+/app", DOCKERFILE)


def test_the_server_is_started_through_the_entrypoint_that_drops_root():
    assert "docker-entrypoint.sh" in DOCKERFILE
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert re.search(r"setpriv\s+--reuid", text) and "exec" in text
    assert "uvicorn" in DOCKERFILE + text and "--workers 1" in DOCKERFILE + text
    assert b"\r\n" not in ENTRYPOINT.read_bytes(), "a shell script with CRLF line endings does not run in the container"


def test_the_entrypoint_never_serves_as_root_when_the_user_is_missing():
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "set -e" in text  # a failed chown or a missing user stops the start instead of falling through as root
