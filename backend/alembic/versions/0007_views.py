"""Current clinical state, contradiction and discharge views."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0007_views"
down_revision = "0006_row_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0007_views.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP VIEW IF EXISTS rule_results CASCADE;
        DROP VIEW IF EXISTS discharge_pending CASCADE;
        DROP VIEW IF EXISTS discharge_medication_changes CASCADE;
        DROP VIEW IF EXISTS discharge_diagnoses CASCADE;
        DROP VIEW IF EXISTS open_requests CASCADE;
        DROP VIEW IF EXISTS current_allergies CASCADE;
        DROP VIEW IF EXISTS current_consents CASCADE;
        DROP VIEW IF EXISTS current_medication_orders CASCADE;
        DROP VIEW IF EXISTS open_medication_plan_actions CASCADE;
        DROP VIEW IF EXISTS latest_observations CASCADE;
    """)
