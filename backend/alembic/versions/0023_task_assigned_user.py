"""AZ-10: tasks assigned by staff user id."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0023_task_assigned_user"
down_revision = "0022_break_glass_frequency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0023_task_assigned_user.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_assigned_user_fk;
        ALTER TABLE tasks DROP COLUMN IF EXISTS assigned_user_id;
    """)
