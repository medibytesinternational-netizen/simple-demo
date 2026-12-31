"""Phase 4 Step 5 (D-AZ-05, D-AZ-07): the real production start-up on PostgreSQL, in a separate process.

Each test gets a new, empty database and a new restricted application login (generated password, dropped after),
migrated by the owner login, the way production is set up. The server process imports app.main (start-up checks)
and runs its lifespan (init_db), so the MFA deadline is fixed and read back by the actual start-up path.
Test-only secrets are generated per run; no real credential is used. Skipped on SQLite."""

from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import NullPool

from app.config import hospital_today, settings

from .helpers import TEST_PASSWORD_LIST

PG = settings.database_url.startswith("postgresql")
pytestmark = pytest.mark.skipif(not PG, reason="the production start-up runs on PostgreSQL only")
BACKEND = Path(__file__).resolve().parent.parent
TODAY = hospital_today()
MFA_KEY = base64.b64encode(os.urandom(32)).decode()  # generated per run

SERVER = """
import json
from datetime import timedelta
from fastapi.testclient import TestClient
import app.main as main
from app.services import mfa, security_rollout
with TestClient(main.app):
    deadline = security_rollout.deadline()
    out = {"deadline": deadline.isoformat() if deadline else None, "mode": mfa.mode()}
    if deadline:
        mfa.hospital_today = lambda: deadline + timedelta(days=1)  # the same running process, the day after
        out["mode_after_deadline"] = mfa.mode()
print("RESULT " + json.dumps(out))
"""


@pytest.fixture()
def production_db(tmp_path):
    admin_url = make_url(settings.migration_database_url or settings.database_url)  # a superuser in both test modes
    admin = create_engine(admin_url, poolclass=NullPool)
    name, role, password = f"mb_p4s5_{secrets.token_hex(4)}", f"mb_p4s5_app_{secrets.token_hex(4)}", secrets.token_urlsafe(24)
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    owner_url = admin_url.set(database=name).render_as_string(hide_password=False)
    app_url = admin_url.set(database=name, username=role, password=password).render_as_string(hide_password=False)
    base = {k: v for k, v in os.environ.items() if not k.startswith("TEST_") and k not in ("DEMO_SQLITE_OK",)}
    try:
        migrate = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, capture_output=True,
                                 text=True, timeout=180,
                                 env={**base, "DATABASE_URL": owner_url, "MIGRATION_DATABASE_URL": "", "CLINICAL_PG_SCHEMA": "1"})
        assert migrate.returncode == 0, migrate.stderr[-1500:]
        from app.db_roles import provision_app_role

        owner = create_engine(owner_url, poolclass=NullPool)
        with owner.begin() as conn:
            provision_app_role(conn, role, password)  # the production login: no DELETE, SELECT+INSERT on security_rollout
        env = {**base, "DATABASE_URL": app_url, "MIGRATION_DATABASE_URL": owner_url, "CLINICAL_PG_SCHEMA": "1",
               "MEDIBYTES_ENV": "production", "SESSION_SECRET": secrets.token_urlsafe(40),
               "SYSTEM_LINK_SECRET": secrets.token_urlsafe(40), "STORAGE_BACKEND": "database",
               "UPLOADS_DIR": str(tmp_path / "uploads"), "MEDIBYTES_BACKGROUND": "0",
               "MFA_MODE": "log", "MFA_LOG_UNTIL": (TODAY + timedelta(days=7)).isoformat(),
               "MFA_REQUIRED_ROLES": "doctor,senior_doctor,junior_doctor,nurse",
               "MFA_ENCRYPTION_KEY": MFA_KEY, "MFA_ENCRYPTION_KEY_ID": "test1", "USER_NOTICES": "on",
               # ASVS 6.2.4: production needs the password list; the demo sign-in is refused (a .env may turn it on)
               "BREACHED_PASSWORDS_MODE": "enforce", "BREACHED_PASSWORDS_FILE": TEST_PASSWORD_LIST, "LOCAL_DEMO_LOGIN": "0"}
        yield env, owner
        owner.dispose()
    finally:
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        admin.dispose()


def start(env, **changes):
    done = subprocess.run([sys.executable, "-c", SERVER], cwd=BACKEND, env={**env, **changes}, capture_output=True,
                          text=True, timeout=240)
    result = next((json.loads(line[7:]) for line in done.stdout.splitlines() if line.startswith("RESULT ")), None)
    return done, result


def stored(owner):
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
        return conn.execute(text("SELECT mfa_log_until FROM security_rollout")).scalar()


def replace_deadline(owner, new_date):
    """What a reviewed deadline migration does (docs/operations/mfa-and-notices-rollout.md), as the owner login."""
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
        conn.execute(text("ALTER TABLE security_rollout DISABLE TRIGGER trg_security_rollout_fixed"))
        conn.execute(text("UPDATE security_rollout SET mfa_log_until = :d WHERE tenant_id = :t"),
                     {"d": new_date, "t": settings.tenant_id})
        conn.execute(text("ALTER TABLE security_rollout ENABLE TRIGGER trg_security_rollout_fixed"))


def test_the_production_start_fixes_reads_and_enforces_the_mfa_deadline(production_db):
    env, owner = production_db
    first = TODAY + timedelta(days=7)

    done, result = start(env)  # first production start in log mode: init_db fixes the deadline
    assert done.returncode == 0, done.stderr[-2500:]
    assert result == {"deadline": first.isoformat(), "mode": "log", "mode_after_deadline": "enforce"}
    assert stored(owner) == first

    done, result = start(env, MFA_LOG_UNTIL=(TODAY + timedelta(days=3)).isoformat())  # a later start reads it back
    assert done.returncode == 0, done.stderr[-2500:]
    assert result["deadline"] == (TODAY + timedelta(days=3)).isoformat()  # configuration may only shorten it
    assert stored(owner) == first  # and does not change the stored one

    done, _ = start(env, MFA_LOG_UNTIL=(TODAY + timedelta(days=10)).isoformat())  # extending is refused
    assert done.returncode != 0 and "cannot be extended by configuration" in done.stderr
    assert stored(owner) == first

    replace_deadline(owner, TODAY)  # a reviewed migration deliberately replaces it; the protections come back on
    with pytest.raises(Exception):
        with owner.begin() as conn:  # the trigger is enabled again: no later change without another migration
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": settings.tenant_id})
            conn.execute(text("UPDATE security_rollout SET mfa_log_until = mfa_log_until + 30"))
    done, result = start(env, MFA_LOG_UNTIL=TODAY.isoformat())
    assert done.returncode == 0, done.stderr[-2500:]
    assert result == {"deadline": TODAY.isoformat(), "mode": "log", "mode_after_deadline": "enforce"}

    replace_deadline(owner, TODAY - timedelta(days=1))  # the period has ended: log can no longer start
    done, _ = start(env, MFA_LOG_UNTIL=TODAY.isoformat())  # any date not past is later than the fixed one
    assert done.returncode != 0 and "cannot be extended by configuration" in done.stderr
    done, _ = start(env, MFA_LOG_UNTIL=(TODAY - timedelta(days=1)).isoformat())  # a past date is refused at once
    assert done.returncode != 0 and "The MFA log period ended on" in done.stderr
    done, result = start(env, MFA_MODE="enforce", MFA_LOG_UNTIL="")
    assert done.returncode == 0, done.stderr[-2500:]
    assert result["mode"] == "enforce"
    for output in (done.stdout, done.stderr):
        assert MFA_KEY not in output and env["SESSION_SECRET"] not in output


@pytest.mark.parametrize("changes, words", [
    ({"USER_NOTICES": "off"}, "USER_NOTICES must be on in production"),
    ({"MFA_MODE": "off"}, "MFA_MODE='off' is refused in production"),
    ({"MFA_REQUIRED_ROLES": "doctor,senior_doctor"}, "leaves out junior_doctor, nurse"),
    ({"MFA_ENCRYPTION_KEY": ""}, "MFA_ENCRYPTION_KEY"),
    ({"MFA_LOG_UNTIL": ""}, "needs MFA_LOG_UNTIL"),
    ({"MFA_LOG_UNTIL": (TODAY + timedelta(days=15)).isoformat()}, "more than 14 days ahead"),
])
def test_unsafe_production_settings_refuse_the_start_before_anything_is_fixed(production_db, changes, words):
    env, owner = production_db
    done, _ = start(env, **changes)
    assert done.returncode != 0 and "Refusing to start" in done.stderr and words in done.stderr, done.stderr[-1500:]
    assert stored(owner) is None  # refused at the configuration check, before init_db wrote a deadline
    assert MFA_KEY not in done.stderr


def test_a_login_that_could_change_the_deadline_refuses_the_start(production_db):
    env, owner = production_db
    role = make_url(env["DATABASE_URL"]).username
    with owner.begin() as conn:
        conn.execute(text(f'GRANT UPDATE ON security_rollout TO "{role}"'))
    done, _ = start(env)
    assert done.returncode != 0 and "can UPDATE security_rollout" in done.stderr, done.stderr[-1500:]
    with owner.begin() as conn:
        conn.execute(text(f'REVOKE UPDATE ON security_rollout FROM "{role}"'))
        conn.execute(text("ALTER TABLE security_rollout DISABLE TRIGGER trg_security_rollout_fixed"))  # left off
    done, _ = start(env)
    assert done.returncode != 0 and "security_rollout triggers are missing or disabled" in done.stderr, done.stderr[-1500:]
