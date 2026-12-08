"""Tenant identity and the write-once clinical record."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0001_core.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP TABLE IF EXISTS drafts, timeline_events, documents, encounters, patients, users, tenants CASCADE;
        DROP FUNCTION IF EXISTS timeline_events_write_once() CASCADE;
        DROP FUNCTION IF EXISTS timeline_events_stamp_xact() CASCADE;
        DROP FUNCTION IF EXISTS norm_key(text) CASCADE;
    """)
