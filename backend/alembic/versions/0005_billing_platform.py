"""Billing, intake, audit and integration workflow tables."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0005_billing_platform"
down_revision = "0004_findings_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0005_billing_platform.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP TABLE IF EXISTS outbound_messages, integration_syncs, audit_entries, llm_calls,
          transcription_jobs, intake_captures, credit_ledger, credit_account,
          claim_reviews, bill_line_items, tariff_items CASCADE;
        DROP FUNCTION IF EXISTS audit_append_only() CASCADE;
    """)
