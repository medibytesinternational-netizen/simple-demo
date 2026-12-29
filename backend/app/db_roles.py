"""PostgreSQL login checks and provisioning for the application role (Phase 4).

Row-level security (alembic 0006) is only a protection if the login the app runs as cannot get around it.
A superuser or a BYPASSRLS login ignores every policy, and an owner can switch security off. So the app
runs as its own login, which owns nothing and can only read and write rows of the tenant it names
(`SELECT set_config('app.tenant_id', ...)`, set at the start of each transaction in db.py). Migrations run
as the owner login (MIGRATION_DATABASE_URL).

    python -m app.provision_db_role medibytes_app                  # production: no DELETE, no TRUNCATE
    python -m app.provision_db_role medibytes_app_demo --allow-delete   # a demo database that resets itself

`medibytes_migrator` is the owner login (MIGRATION_DATABASE_URL); `medibytes_app` is the runtime login
(DATABASE_URL). Passwords are generated and kept by the deployment administrator, never committed.
The production login has no DELETE: demo reset, the demo seed and the legacy purge need the separate
demo login, and ended sign-in sessions are removed by `python -m app.purge_ended_sessions`.

Run provisioning again after a migration adds a table: new tables are not granted to the login automatically.
"""

from __future__ import annotations

import re

from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
_TENANT_TABLES = """
    SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND EXISTS (
      SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
"""


def role_problems(connection: Connection) -> list[str]:
    """Why the connected login could bypass or switch off row-level security. Empty means it cannot."""
    attrs = connection.execute(text(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication FROM pg_roles WHERE rolname = current_user"
    )).one()
    problems = [
        message for flag, message in zip(attrs, (
            "the application login is a superuser, which ignores row-level security",
            "the application login has BYPASSRLS, which ignores row-level security",
            "the application login can create roles",
            "the application login can create databases",
            "the application login has the REPLICATION attribute, which reads rows without row-level security",
        )) if flag
    ]
    owned = connection.execute(text(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v') AND pg_has_role(current_user, c.relowner, 'USAGE')"
    )).scalar_one()
    if owned:
        problems.append(f"the application login owns, or belongs to a role that owns, {owned} tables or views: "
                        "an owner can switch row-level security off (run migrations as MIGRATION_DATABASE_URL)")
    if connection.execute(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")).scalar_one():
        problems.append("the application login can create objects in schema public")
    return problems


def delete_problems(connection: Connection) -> list[str]:
    """A production login must not be able to DELETE or TRUNCATE anything. Empty means it cannot."""
    count = connection.execute(text(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND "
        "(has_table_privilege(current_user, c.oid, 'DELETE') OR has_table_privilege(current_user, c.oid, 'TRUNCATE'))"
    )).scalar_one()
    if not count:
        return []
    return [f"the application login can DELETE or TRUNCATE {count} tables: the production login must not "
            "(demo reset needs the separate demo login)"]


def audit_problems(connection: Connection) -> list[str]:
    """Why the audit trail is not append-only for this login: it can UPDATE or TRUNCATE audit_entries, or the
    trigger that refuses changes is missing or switched off. (DELETE is delete_problems' business.)"""
    problems = []
    for privilege in ("UPDATE", "TRUNCATE"):
        if connection.execute(text("SELECT has_table_privilege(current_user, 'audit_entries', :p)"), {"p": privilege}).scalar_one():
            problems.append(f"the application login can {privilege} audit_entries: it may only SELECT and INSERT")
    triggers = set(connection.execute(text(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = 'audit_entries'::regclass AND NOT tgisinternal AND tgenabled IN ('O', 'A')"
    )).scalars())
    if not {"trg_audit_append_only", "trg_audit_no_truncate"} <= triggers:
        problems.append("the audit_entries append-only triggers are missing or disabled (run migration 0011)")
    return problems


# SELECT and INSERT only, for every login: the MFA deadline is fixed (D-AZ-05) and the read trail is append-only (D-AZ-09).
FIXED_TABLES = ("security_rollout", "patient_reads")


def rollout_problems(connection: Connection) -> list[str]:
    """Why a FIXED_TABLES table is not fixed for this login: it can UPDATE, DELETE or TRUNCATE one (the MFA deadline,
    the read trail), or the trigger that refuses changes to security_rollout is missing or switched off. A table its
    migration has not made yet is skipped."""
    problems = [f"the application login can {privilege} {table}: it may only SELECT and INSERT"
                for table in FIXED_TABLES
                if connection.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}).scalar() is not None
                for privilege in ("UPDATE", "DELETE", "TRUNCATE")
                if connection.execute(text("SELECT has_table_privilege(current_user, :t, :p)"),
                                      {"t": table, "p": privilege}).scalar_one()]
    if connection.execute(text("SELECT to_regclass('public.security_rollout')")).scalar() is None:
        return problems
    triggers = set(connection.execute(text(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = 'security_rollout'::regclass AND NOT tgisinternal AND tgenabled IN ('O', 'A')"
    )).scalars())
    if not {"trg_security_rollout_fixed", "trg_security_rollout_no_truncate"} <= triggers:
        problems.append("the security_rollout triggers are missing or disabled (run migration 0020)")
    return problems


def grant_problems(connection: Connection) -> list[str]:
    """Tenant tables the login cannot use as provision_app_role grants: SELECT and INSERT everywhere, UPDATE except on
    audit_entries. A table added by a migration is not granted until the login is provisioned again, and then every
    write to it fails (for user_notices: every credential change), so production refuses to start instead."""
    missing = []
    for (table,) in connection.execute(text(_TENANT_TABLES + " ORDER BY c.relname")).all():
        needed = ("SELECT", "INSERT") if table == "audit_entries" or table in FIXED_TABLES else ("SELECT", "INSERT", "UPDATE")
        lacking = [p for p in needed
                   if not connection.execute(text("SELECT has_table_privilege(current_user, :t, :p)"),
                                             {"t": table, "p": p}).scalar_one()]
        if lacking:
            missing.append(f"table {table}: the application login lacks {', '.join(lacking)} "
                           "(run python -m app.provision_db_role again after the migration)")
    return missing


def login_can_delete(db) -> bool:
    """Whether the session's login may DELETE from the clinical tables, which the demo reset and purge need.
    On SQLite: whether the database is marked 'demo' (db._ensure_sqlite_audit_guard), as its audit trigger refuses otherwise."""
    if db.get_bind().dialect.name != "postgresql":
        return db.execute(text("SELECT environment FROM audit_guard LIMIT 1")).scalar() == "demo"
    return bool(db.execute(text("SELECT has_table_privilege(current_user, 'patients', 'DELETE')")).scalar())


def rls_problems(connection: Connection) -> list[str]:
    """Tables on which row-level security is off, not forced, or has no tenant policy: every table with a
    tenant_id column, and `tenants` itself (keyed by id)."""
    rows = connection.execute(text(f"""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
               EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid AND p.polcmd = '*'
                       AND pg_get_expr(p.polqual, p.polrelid) LIKE '%app.tenant_id%'
                       AND pg_get_expr(p.polwithcheck, p.polrelid) LIKE '%app.tenant_id%') AS has_policy
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND (c.relname = 'tenants' OR EXISTS (
          SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped))
        ORDER BY c.relname
    """)).all()
    return [
        f"table {name}: row-level security is {'off' if not enabled else 'not forced' if not forced else 'missing its tenant policy'}"
        for name, enabled, forced, has_policy in rows if not (enabled and forced and has_policy)
    ]


def provision_app_role(connection: Connection, role: str, password: str, *, allow_delete: bool = False) -> None:
    """Create or reset the application login and grant it what the app needs, as the owner login.

    It gets SELECT/INSERT/UPDATE (and DELETE only with allow_delete) on the tenant tables, except audit_entries:
    SELECT and INSERT only (and DELETE with allow_delete, never UPDATE), and FIXED_TABLES: SELECT and INSERT only,
    even with allow_delete. It gets SELECT on
    the shared reference tables, the tenant list and the views. It gets nothing on alembic_version.
    """
    if not ROLE_NAME.match(role):
        raise ValueError("The role name must be 3-41 lowercase letters, digits or underscores, starting with a letter")
    if not password:
        raise ValueError("A password is required")
    name = sql.Identifier(role)
    cursor = connection.connection.driver_connection.cursor()
    try:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        verb = "ALTER" if cursor.fetchone() else "CREATE"
        cursor.execute(sql.SQL(
            "{} ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION INHERIT PASSWORD {}"
        ).format(sql.SQL(verb), name, sql.Literal(password)))
        cursor.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(name))
        cursor.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(name))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        privileges = "SELECT, INSERT, UPDATE, DELETE" if allow_delete else "SELECT, INSERT, UPDATE"
        # The audit trail is append-only: never UPDATE, and DELETE only for the demo login.
        audit_privileges = "SELECT, INSERT, DELETE" if allow_delete else "SELECT, INSERT"
        cursor.execute(_TENANT_TABLES)
        tenant_tables = {row[0] for row in cursor.fetchall()}
        cursor.execute("SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v')")
        for table, _kind in cursor.fetchall():
            if table == "alembic_version":
                continue
            grant = ("SELECT, INSERT" if table in FIXED_TABLES else audit_privileges if table == "audit_entries"
                     else privileges if table in tenant_tables else "SELECT")
            cursor.execute(sql.SQL("GRANT {} ON {} TO {}").format(sql.SQL(grant), sql.Identifier(table), name))
    finally:
        cursor.close()
