"""Force tenant row-level security on each tenant-owned table."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0006_row_security"
down_revision = "0005_billing_platform"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0006_rls.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DO $$ DECLARE t text; BEGIN
          FOR t IN SELECT table_name FROM information_schema.columns
                   WHERE table_schema = 'public' AND column_name = 'tenant_id'
                     AND table_name IN (SELECT tablename FROM pg_tables WHERE schemaname = 'public')
          LOOP
            EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
            EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
          END LOOP;
        END $$;
    """)
