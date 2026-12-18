# AUD-23 Remediation Report: Phase 10 database and storage gaps

You chose "Small safe fixes only". Per item:

| Item | Result |
| --- | --- |
| `leakage._tariff` committed the caller's pending work | **Fixed**: it flushes, not commits (`services/leakage.py`). |
| Orphaned encrypted objects, no sweep | **Added a read-only report**: `python -m app.migrate_files --orphans` lists objects of this hospital that no file row points at, and rows whose object is missing. Deletes nothing. |
| Demo-reset deletes not tenant-scoped (`seed.py`) | **Not changed in code.** The route is already refused for a production hospital and without the demo DB login (`routes/hospital.py`), startup seeding needs the same login, and PostgreSQL row-level security scopes deletes. Documented in the README. |
| No re-encryption on key rotation | Documented (README open items); not built. |
| Files held in memory, not streamed | Documented; upload cap stays 12 MB (AUD-14); not built. |
| No backups, restore drill, checkpoint storage | Documented as a go-live task on the database host; not buildable in this repo. |

## Tests
`tests/test_aud23_small_gaps.py` (3): the tariff read does not commit pending work (fails with the old `commit()`, passes with the fix); the orphan report lists a stray object, ignores another hospital's object and deletes nothing; it flags a row whose object is gone. With `test_f13_leakage.py` and `test_phase7_storage.py`: 55 passed, 6 skipped (the skipped ones need an S3 server).

## Remaining risks
- An empty tariff is now filled in for that read only and is not saved by a GET; the normal start-up seed still saves it.
- The orphan report can list an object whose row is not committed yet; run it when the app is quiet and delete by hand only what a second run still lists. S3 listing was not run (no S3 server here).
- Items marked "documented" are still open.
