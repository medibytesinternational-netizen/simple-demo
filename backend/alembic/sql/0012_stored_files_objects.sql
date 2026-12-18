-- ─────────────────────────────────────────────── file bytes outside the database (Phase 7)
-- stored_files stays the index, the ownership record and the integrity record (sha256, size). A file's bytes are
-- either here (storage = 'db', the default and every existing row) or in an encrypted object (storage = 'object').
-- `content` may now be empty, but only for an object row. object_key is made by the server as
-- <tenant id>/<random>, and must start with the row's own tenant id. verified_at is set by the migration utility
-- once an encrypted copy has been read back and checked; a 'db' row with an object_key and no verified_at is a
-- copy in progress, and one with verified_at is ready to be switched.
ALTER TABLE stored_files
  ADD COLUMN storage     text NOT NULL DEFAULT 'db' CHECK (storage IN ('db', 'object')),
  ADD COLUMN object_key  text,
  ADD COLUMN enc_key_id  text,
  ADD COLUMN verified_at timestamptz,
  ALTER COLUMN content DROP NOT NULL;

DO $$
DECLARE name text;
BEGIN
  SELECT conname INTO name FROM pg_constraint
   WHERE conrelid = 'stored_files'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%octet_length%';
  IF name IS NOT NULL THEN EXECUTE format('ALTER TABLE stored_files DROP CONSTRAINT %I', name); END IF;
END $$;

ALTER TABLE stored_files
  ADD CONSTRAINT stored_files_location CHECK (
    (storage = 'db' AND content IS NOT NULL AND size_bytes = octet_length(content))
    OR (storage = 'object' AND object_key IS NOT NULL AND enc_key_id IS NOT NULL)),
  ADD CONSTRAINT stored_files_object_key_shape CHECK (
    object_key IS NULL
    OR (object_key ~ '^[A-Za-z0-9_-]{1,32}/[0-9a-f]{32}$' AND split_part(object_key, '/', 1) = tenant_id));
CREATE UNIQUE INDEX ux_stored_files_object_key ON stored_files (object_key) WHERE object_key IS NOT NULL;
