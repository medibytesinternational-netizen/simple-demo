# The derived layer: what it is and what the app may do with it (Phase 8 decision)

**Decision: keep it, as a verified shadow. Do not build a live projector now, and do not remove anything.**

The derived layer is the three concept tables (`concepts`, `concept_aliases`, `concept_relations`), the eight `*_facts`
tables and the 16 views (`rule_results` and the views it reads, `current_*`, `latest_observations`, `discharge_*`,
`open_*`). It is created by Alembic `0003` and `0007` and mirrored in `clinical-db/schema.sql`.

* **Source of truth: the timeline events** (and the other ordinary tables). The running app reads and writes only those.
  It never reads or writes the derived layer; on a live clinical-schema database the fact and concept tables stay empty.
* **Who fills it:** the reference projector `clinical-db/tools/project.py`, run by `backend/tools/migrate_sqlite.py`
  (the one-time SQLite import) and by CI. It is a pure, repeatable function of the events: same events, same rows and
  ids, in any order. A fact is never edited; it is rebuilt from its event.
* **What it is for today:** proof. `verify.sql` shows the SQL rule views return what the Python rules return for the seeded
  patient; `coverage.sql` and `tools/coverage.py` show every event type the code can write is declared and projects.
  It is also the starting point for future SQL reporting.
* **Row security:** every fact table is tenant-scoped with forced row-level security; the concept tables are read-only shared
  vocabulary; every view is `security_invoker`, so it runs as the caller and row security applies. Tests enforce all three.

## Rules while it stays a shadow

1. Do not make a screen, API, report or job read the fact tables or views. After an import they are only as fresh as the
   import. `tests/test_phase8_derived_layer.py` fails if app code names any of them.
2. If a feature needs derived rows, that is the decision to build the projector (Option B in the Phase 8 report): a single
   writer, run in the same transaction as the event or from a replayable queue, with a rebuild command, before any reader.
3. Never write a fact by hand: it would be a second source of truth.
4. Removing the layer (Option C) is a destructive migration and needs explicit approval; it would also remove the SQL
   verification CI relies on.
