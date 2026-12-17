# AUD-05 remediation report: SQLite in production

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## Decision (from the user, this session)
Audit marked AUD-05 "needs lead approval". Options offered: refuse outright, refuse with a demo opt-in, or document only.
**Chosen: refuse, with a demo opt-in.** This matches the Phase 10 recommendation (D2).

## What changed
- `backend/app/config.py`: new setting `demo_sqlite_ok` (env `DEMO_SQLITE_OK`, off unless set to 1/true/yes/on). `startup_problems` now refuses `MEDIBYTES_ENV=production` when `DATABASE_URL` is SQLite and the setting is off. The message says what to do (use PostgreSQL, or declare a synthetic-data demo) and carries no secret.
- `README.md` (Railway section): the recipe now includes `DEMO_SQLITE_OK=1`, states that the Railway service is a synthetic-data demo that must never hold real patient data, and explains why. The database-protections paragraph says the same.
- Tests: new `backend/tests/test_aud05_sqlite_production.py` (9 tests). Three older tests assumed production-on-SQLite started with no opt-in, so each now sets the opt-in: `test_phase4_rls.py::test_sqlite_and_development_need_no_migration_login`, `test_phase2_auth.py::test_startup_refuses_unsafe_configurations` and `::test_production_with_both_secrets_starts_and_development_needs_none`. Their other assertions are unchanged.

What the rule does and does not touch:
- Production on SQLite without the opt-in: refused at start-up.
- Production on SQLite with `DEMO_SQLITE_OK=1`: starts, every other production check (secrets, different secrets, secure cookie, demo reset blocked) still applies.
- Production on PostgreSQL: unaffected. Development, test and unset environment: unaffected.

## Needed action for the live Railway service
Add `DEMO_SQLITE_OK=1` to the service's variables **before** the next deploy that includes this change, or the service will refuse to start (health check fails, Railway retries up to 5 times). I did not touch any deployment.

## Tests
- New file: 9 passed (config rule, opt-in does not skip other checks, off by default, PG unaffected, plus two real start-ups of `app.main` in production mode on SQLite: refused without the opt-in, starts with it).
- Config-related files (`test_aud05`, `test_phase2_auth`, `test_phase4_rls`, `test_phase5_audit`, `test_phase7_storage`, `test_aud04_dependencies`): 179 passed, 41 skipped, 1 failed. The one failure was the old `test_production_with_both_secrets_starts...`, fixed as above and re-run: 17 passed in that file's start/refuse tests.
- Every other test file that mentions production: 82 passed, 1 skipped.
- Full SQLite suite not re-run (the change only affects start-up validation, covered above).

## Remaining risks
- The opt-in is a label, not a control. Anyone who sets `DEMO_SQLITE_OK=1` can still put real patient data on SQLite. Only people and the README stop that.
- The Phase 10 report in `docs/postgresql/reports/` still says the guard was "not added"; it is a dated record and was left unchanged.
- Not run: PostgreSQL suites (Docker stopped). The new rule only fires for SQLite URLs.
- Other audit items on the same theme (AUD-13 unset environment starts in the weakest mode, AUD-23 Phase 10 gaps) are untouched.
