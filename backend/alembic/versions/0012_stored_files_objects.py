"""File bytes may live in an encrypted object outside the database (stored_files.storage, object_key, enc_key_id)."""

from alembic import op

from app.db_migrations import execute_sql, execute_sql_asset

revision = "0012_stored_files_objects"
down_revision = "0011_audit_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0012_stored_files_objects.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM stored_files WHERE content IS NULL) THEN
            RAISE EXCEPTION 'files exist only outside the database: switch them back and copy them in first';
          END IF;
        END $$;
        DROP INDEX IF EXISTS ux_stored_files_object_key;
        ALTER TABLE stored_files
          DROP CONSTRAINT IF EXISTS stored_files_location,
          DROP CONSTRAINT IF EXISTS stored_files_object_key_shape,
          DROP COLUMN storage, DROP COLUMN object_key, DROP COLUMN enc_key_id, DROP COLUMN verified_at,
          ALTER COLUMN content SET NOT NULL,
          ADD CONSTRAINT stored_files_size_matches CHECK (size_bytes = octet_length(content));
    """)
