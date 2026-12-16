-- ─────────────────────────────────────────────────────────────── row-level security on tenants
-- 0006 secured every table with a tenant_id column. `tenants` has `id` instead, so it was left out and every
-- hospital's login could read every hospital's name, time zone and environment (demo / production).
-- Now a login sees, and can write, only the row of the hospital named in app.tenant_id. A missing or
-- unknown hospital sees nothing. Foreign keys to tenants(id) are unaffected: referential-integrity
-- checks always bypass row-level security.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants
  USING (id = current_setting('app.tenant_id', true))
  WITH CHECK (id = current_setting('app.tenant_id', true));
