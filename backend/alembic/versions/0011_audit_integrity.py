"""Audit integrity: a per-hospital hash chain and an append-only trigger that fails closed."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0011_audit_integrity"
down_revision = "0010_tenants_row_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0011_audit_integrity.sql")


def downgrade() -> None:
    # Back to the 0005 behaviour: updates and deletes refused only in a production tenant.
    execute_sql(op.get_bind(), """
        DROP TRIGGER IF EXISTS trg_audit_no_truncate ON audit_entries;
        CREATE OR REPLACE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF (SELECT environment FROM tenants WHERE id = OLD.tenant_id) = 'production' THEN
            RAISE EXCEPTION 'audit entries are append-only in production' USING ERRCODE = 'integrity_constraint_violation';
          END IF;
          RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
        END $$;
        DROP INDEX IF EXISTS ux_audit_seq;
        ALTER TABLE audit_entries DROP COLUMN IF EXISTS seq, DROP COLUMN IF EXISTS prev_hash, DROP COLUMN IF EXISTS row_hash;
    """)
