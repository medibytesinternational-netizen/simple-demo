# AUD-13 remediation report: a missing MEDIBYTES_ENV

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
`MEDIBYTES_ENV` defaults to empty, and the production checks run only when it is `production`. If the variable was forgotten
on a real deployment, the app started in its weakest mode: session cookie not marked Secure, a random session key per start
(or none checked), and the demo reset (which deletes patient data and the audit trail) allowed. Nothing told anyone.

## What changed
- `backend/app/config.py::startup_problems`: if `MEDIBYTES_ENV` is empty and `DATABASE_URL` or `MIGRATION_DATABASE_URL`
  points at a database on another machine, the server refuses to start. The message says to set `production`, or `development`
  to state that a remote database is for development. It never prints the address, user or password.
- "Local" means: SQLite (any file), no host (a local socket), `localhost`, `127.0.0.1` or `::1`. An unreadable URL is treated as
  not local. Setting any valid value (`development`, `production`, `test`) is accepted as before.
- This is the second of the two fixes the audit offered ("refuse to start when a non-local database URL is used without an
  explicit environment"). I did not change the default itself, so a plain local run with no variables still works.
- `README.md`: the settings table and a short paragraph describe the rule.

## Tests
- New `backend/tests/test_aud13_environment_required.py` (13 cases): three remote URLs (internal host, Railway-style host,
  IP address) with an empty environment are refused, one problem each, with no password or host in the message; a remote
  migration login is refused too; six local URLs (two SQLite, `127.0.0.1:55432`, `localhost`, `[::1]`, socket) still start;
  `development`, `production` and `test` are accepted with a remote database. The 4 refusal cases failed before the change, all pass now.
- Config and startup suites (AUD-05, phase 2 auth, phase 4 RLS, AUD-04, AUD-13): 143 passed, 30 skipped.
- Full SQLite suite: **1669 passed, 60 skipped, 0 failed**.

## Action for you
Every existing deployment that has a remote database must already have `MEDIBYTES_ENV` set, or it will now refuse to start
after the next deploy, and say why in the log. The Railway recipe in the README already sets `production`. Check any other
environment (staging, a colleague's setup that points at a shared database) before deploying.

## Not covered (stated)
- A forgotten variable on a deployment whose database is SQLite or `localhost` is not caught: it looks like a local run. The
  Railway demo uses SQLite, so a forgotten `MEDIBYTES_ENV` there would still start in the weak mode. I did not add hosting-platform
  detection (Railway variables); that would be a guess about the platform. The Dockerfile is AUD-19 and was not touched.
- The default is still "empty = development" for local runs.
- PostgreSQL suites not run: the change is in startup checks only.
