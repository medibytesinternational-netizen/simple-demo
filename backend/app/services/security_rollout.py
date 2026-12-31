"""D-AZ-05 (2026-12-29): the hospital's MFA log-period deadline, fixed in the database at the first production start.

Production may start in MFA_MODE=log for at most config.MFA_LOG_MAX_DAYS days (MFA_LOG_UNTIL), then MFA is enforced
for every role. The first start writes the hospital's deadline into security_rollout (migration 0020); every later start
reads it back, and MFA_LOG_UNTIL can then only shorten it, never extend it. A first start in enforce mode fixes a
deadline already past, so a later switch to log is refused too.

The row cannot be changed by the application: the application login holds SELECT and INSERT only (db_roles), and a
trigger refuses UPDATE, DELETE and TRUNCATE for every login. Only a reviewed Alembic migration, run by the technical lead
with the owner login, may change it (docs/operations/mfa-and-notices-rollout.md). Concurrent starts insert with
ON CONFLICT DO NOTHING (and init_db holds its advisory lock), so the first write wins and every process reads that one.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..config import Settings, mfa_log_deadline

_deadline: date | None = None  # this process's deadline once establish ran (production on PostgreSQL)


def deadline() -> date | None:
    return _deadline


def establish(connection: Connection, config: Settings, today: date) -> date | None:
    """Fix the hospital's deadline if none is stored yet, and return the one in force (None outside production).
    Raises RuntimeError ("Refusing to start: ...") when log mode would extend the stored deadline or it has passed.
    The connection must have app.tenant_id set to config.tenant_id; the tenant is also named in every statement."""
    global _deadline
    if config.medibytes_env != "production":
        return None
    log = config.mfa_mode == "log"
    wanted = mfa_log_deadline(config) if log else today - timedelta(days=1)  # startup_problems refused a bad one
    connection.execute(text("INSERT INTO security_rollout (tenant_id, mfa_log_until) VALUES (:tenant, :until) "
                            "ON CONFLICT (tenant_id) DO NOTHING"), {"tenant": config.tenant_id, "until": wanted})
    stored = connection.execute(text("SELECT mfa_log_until FROM security_rollout WHERE tenant_id = :tenant"),
                                {"tenant": config.tenant_id}).scalar_one()
    if log and wanted > stored:
        raise RuntimeError(f"Refusing to start: MFA_LOG_UNTIL={wanted} is later than this hospital's MFA deadline "
                           f"{stored}, fixed at the first production start. It cannot be extended by configuration: "
                           "only a reviewed migration may change it (docs/operations/mfa-and-notices-rollout.md)")
    if log and stored < today:
        raise RuntimeError(f"Refusing to start: this hospital's MFA log period ended on {stored}: set MFA_MODE=enforce")
    _deadline = min(stored, wanted) if log else stored
    return _deadline
