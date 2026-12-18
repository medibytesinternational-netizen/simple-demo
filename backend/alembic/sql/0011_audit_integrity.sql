-- ─────────────────────────────────────────────────────────────── audit integrity (Phase 5)
-- 1. A per-hospital SHA-256 hash chain. New entries get seq (1, 2, ...), prev_hash (the previous entry's
--    row_hash; the first one points at a digest of all older entries) and row_hash. Entries written before
--    this migration keep NULL here: they are legacy, unchained history and are not rewritten or backfilled.
-- 2. The append-only trigger now blocks UPDATE and TRUNCATE always, and DELETE unless the hospital's tenants
--    row says environment = 'demo'. A missing or unreadable tenants row (no app.tenant_id, no such hospital)
--    refuses the DELETE instead of allowing it.
ALTER TABLE audit_entries
  ADD COLUMN seq       bigint,
  ADD COLUMN prev_hash bytea,
  ADD COLUMN row_hash  bytea;
CREATE UNIQUE INDEX ux_audit_seq ON audit_entries (tenant_id, seq) WHERE seq IS NOT NULL;

CREATE OR REPLACE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  env text;
BEGIN
  IF TG_OP IN ('UPDATE', 'TRUNCATE') THEN
    RAISE EXCEPTION 'audit entries cannot be changed or truncated' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT environment INTO env FROM tenants WHERE id = OLD.tenant_id;
  IF env IS DISTINCT FROM 'demo' THEN
    RAISE EXCEPTION 'audit entries can be deleted only in a demo hospital' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER trg_audit_no_truncate BEFORE TRUNCATE ON audit_entries
  FOR EACH STATEMENT EXECUTE FUNCTION audit_append_only();
