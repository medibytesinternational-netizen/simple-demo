"""Authorization Phase 5: the patient read trail (AZ-06) and break-glass review columns (AZ-05)."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0021_patient_reads"
down_revision = "0020_security_rollout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0021_patient_reads.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP TABLE IF EXISTS patient_reads CASCADE;
        ALTER TABLE break_glass_access DROP CONSTRAINT IF EXISTS break_glass_reviewed_together;
        ALTER TABLE break_glass_access DROP COLUMN IF EXISTS reviewed_at;
        ALTER TABLE break_glass_access DROP COLUMN IF EXISTS reviewed_by;
    """)
