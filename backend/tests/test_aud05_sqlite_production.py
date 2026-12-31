"""AUD-05: MEDIBYTES_ENV=production must not run on SQLite unless the deployment says it is a synthetic-data demo."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import Settings, startup_problems

from .helpers import PRODUCTION_SECURITY, PRODUCTION_SECURITY_ENV

SECRETS = {"session_secret": "s" * 40, "system_link_secret": "t" * 40}
PG = "postgresql+psycopg://medibytes_app:x@db/medibytes"
OWNER = "postgresql+psycopg://medibytes_migrator:y@db/medibytes"


def _config(**changes) -> Settings:
    base = dict(medibytes_env="production", database_url="sqlite:///x.db", clinical_pg_schema=False,
                migration_database_url="", demo_sqlite_ok=False, **SECRETS, **PRODUCTION_SECURITY)
    return dataclasses.replace(Settings(), **{**base, **changes})


def _sqlite_problems(config: Settings) -> list[str]:
    return [p for p in startup_problems(config, under_pytest=False) if "SQLite" in p]


def test_production_on_sqlite_is_refused():
    problems = startup_problems(_config(), under_pytest=False)
    assert len(problems) == 1 and "DEMO_SQLITE_OK=1" in problems[0]
    assert not any(value in p for value in SECRETS.values() for p in problems)


def test_the_demo_opt_in_lets_production_run_on_sqlite():
    assert startup_problems(_config(demo_sqlite_ok=True), under_pytest=False) == []


def test_the_opt_in_does_not_replace_the_other_production_checks():
    problems = startup_problems(_config(demo_sqlite_ok=True, session_secret="short"), under_pytest=False)
    assert any("SESSION_SECRET" in p for p in problems)


@pytest.mark.parametrize("env", ["", "development"])
def test_development_on_sqlite_needs_no_opt_in(env):
    assert startup_problems(_config(medibytes_env=env), under_pytest=False) == []


def test_postgresql_production_is_not_affected():
    config = _config(database_url=PG, clinical_pg_schema=True, migration_database_url=OWNER)
    assert startup_problems(config, under_pytest=False) == []
    assert _sqlite_problems(config) == []


# ---------- Authorization AZ-14: production PostgreSQL only with the clinical schema (row-level security) ----------

@pytest.mark.parametrize("url", [PG, "postgresql://medibytes_app:x@db/medibytes"])
def test_production_postgresql_without_the_clinical_schema_is_refused(url):
    problems = startup_problems(_config(database_url=url, clinical_pg_schema=False, migration_database_url=OWNER),
                                under_pytest=False)
    assert len(problems) == 1 and "CLINICAL_PG_SCHEMA=1" in problems[0] and "row-level security" in problems[0]
    assert "medibytes_app" not in problems[0] and ":x@" not in problems[0]  # never the login or password


def test_the_demo_opt_in_does_not_excuse_postgresql_without_the_clinical_schema():
    config = _config(database_url=PG, clinical_pg_schema=False, migration_database_url=OWNER, demo_sqlite_ok=True)
    assert any("CLINICAL_PG_SCHEMA=1" in p for p in startup_problems(config, under_pytest=False))  # no override


@pytest.mark.parametrize("env", ["", "development"])
def test_postgresql_without_the_clinical_schema_still_runs_outside_production(env):
    config = _config(medibytes_env=env, database_url="postgresql+psycopg://u:p@localhost/m", clinical_pg_schema=False)
    assert not any("CLINICAL_PG_SCHEMA" in p for p in startup_problems(config, under_pytest=False))


def test_the_opt_in_is_off_unless_asked_for(monkeypatch):
    monkeypatch.delenv("DEMO_SQLITE_OK", raising=False)
    assert Settings().demo_sqlite_ok is False


def _start(tmp_path, **env_values):
    """Really start the app, the way the server does, in production mode on a SQLite file."""
    backend = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL", "DEMO_SQLITE_OK")}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/p.db", CLINICAL_PG_SCHEMA="0",
               MEDIBYTES_ENV="production", SESSION_SECRET="s" * 40, SYSTEM_LINK_SECRET="t" * 40,
               UPLOADS_DIR=str(tmp_path / "uploads"), **PRODUCTION_SECURITY_ENV)
    env.update(env_values)
    return subprocess.run([sys.executable, "-c", "import app.main"], cwd=backend, env=env,
                          capture_output=True, text=True, timeout=120)


def test_the_server_refuses_production_on_sqlite(tmp_path):
    result = _start(tmp_path)
    assert result.returncode != 0
    assert "Refusing to start" in result.stderr and "DEMO_SQLITE_OK" in result.stderr


def test_the_server_starts_in_production_on_sqlite_as_a_declared_demo(tmp_path):
    result = _start(tmp_path, DEMO_SQLITE_OK="1")
    assert result.returncode == 0, result.stderr
