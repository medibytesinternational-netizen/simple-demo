"""AUD-13: a forgotten MEDIBYTES_ENV must not start the app in its weakest mode against a real database."""

from __future__ import annotations

import dataclasses

import pytest

from app.config import Settings, startup_problems

PASSWORD = "p4ssw0rd-do-not-print"


def _config(**changes) -> Settings:
    base = dict(medibytes_env="", database_url="sqlite:///x.db", clinical_pg_schema=False, migration_database_url="")
    return dataclasses.replace(Settings(), **{**base, **changes})


def _env_problems(config: Settings) -> list[str]:
    return [p for p in startup_problems(config, under_pytest=False) if "MEDIBYTES_ENV" in p and "not set" in p]


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+psycopg://app:{PASSWORD}@db.internal:5432/medibytes",
        f"postgresql+psycopg://app:{PASSWORD}@containers-us-west-1.railway.app:7000/railway",
        f"postgresql+psycopg://app:{PASSWORD}@10.0.0.5/medibytes",
    ],
)
def test_a_remote_database_without_an_environment_is_refused(url):
    problems = _env_problems(_config(database_url=url, clinical_pg_schema=False))
    assert len(problems) == 1
    assert "MEDIBYTES_ENV=development" in problems[0] and "production" in problems[0]
    assert PASSWORD not in problems[0] and "db.internal" not in problems[0]  # names only, never the address or password


def test_a_remote_migration_login_without_an_environment_is_refused_too():
    config = _config(database_url="postgresql+psycopg://app:x@localhost/m", migration_database_url="postgresql+psycopg://own:y@db.internal/m")
    assert len(_env_problems(config)) == 1


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///x.db",
        "sqlite:////data/medibytes.db",
        "postgresql+psycopg://postgres:postgres@127.0.0.1:55432/test",
        "postgresql+psycopg://postgres:postgres@localhost:5432/medibytes",
        "postgresql+psycopg://postgres:postgres@[::1]:5432/medibytes",
        "postgresql+psycopg:///medibytes",
    ],
)
def test_local_development_without_an_environment_still_starts(url):
    assert _env_problems(_config(database_url=url)) == []


@pytest.mark.parametrize("env", ["development", "production", "test"])
def test_an_explicit_environment_is_accepted_for_a_remote_database(env):
    config = _config(medibytes_env=env, database_url="postgresql+psycopg://app:x@db.internal/m", clinical_pg_schema=False)
    assert _env_problems(config) == []
