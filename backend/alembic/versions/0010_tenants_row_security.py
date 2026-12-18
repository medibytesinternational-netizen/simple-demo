"""Row-level security on tenants: a hospital's login sees only its own tenant row."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0010_tenants_row_security"
down_revision = "0009_user_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0010_tenants_rls.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP POLICY IF EXISTS tenant_isolation ON tenants;
        ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE tenants DISABLE ROW LEVEL SECURITY;
    """)
