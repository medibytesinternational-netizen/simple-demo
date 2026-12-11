"""Rule catalogue, findings and clinical workflow tables."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0004_findings_workflows"
down_revision = "0003_concepts_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0004_findings_workflows.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP TABLE IF EXISTS f06_reconciliation_decisions, document_requests, referrals,
          investigation_requests, alerts, tasks, findings, contradiction_rules CASCADE;
    """)
