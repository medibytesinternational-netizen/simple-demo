"""Phase 4, task 3: care-team assignments, break-glass access and log-mode observations, with tenant row-level
security. Nothing refuses access yet."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0018_care_team"
down_revision = "0017_security_alerts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0018_care_team.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
DROP TABLE IF EXISTS care_team_observations CASCADE;
DROP TABLE IF EXISTS break_glass_access CASCADE;
DROP TABLE IF EXISTS care_team_assignments CASCADE;
""")
