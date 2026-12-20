# AUD-19 remediation report: public API docs and a container that runs as root

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
- `/docs`, `/redoc` and `/openapi.json` were served to anyone without sign-in (the sign-in check covers only `/api/`). They list every
  route and field.
- The Dockerfile had no `USER` line, so the server ran as root inside the container, which makes any file-handling bug
  (such as AUD-01, path traversal) more serious.

## What changed
- `backend/app/main.py`: with `MEDIBYTES_ENV=production` the app is created without the three documentation URLs. Development and
  test keep them.
- `Dockerfile`: creates an unprivileged user `app` (uid 10001), gives it `/app`, and starts the server through a new
  `docker-entrypoint.sh`.
- New `docker-entrypoint.sh` (LF line endings): starts as root only long enough to `chown -R app:app /data`, then `exec setpriv
  --reuid=app --regid=app --init-groups uvicorn ... --workers 1`. Reason: a platform volume (the Railway volume at `/data`) arrives
  owned by root, and a plain `USER app` would stop the SQLite database and uploads from being written. `set -e` means a failed
  chown stops the start instead of falling through as root.

## Checks
- Real container (Docker build, then run with a volume that held a root-owned file, in production mode on SQLite with fake test secrets):
  the health check answered 200; the server process (PID 1) ran as uid 10001, not 0; the root-owned file in the volume became owned
  by 10001 and the new `medibytes.db` was created by it; `/docs`, `/redoc`, `/openapi.json` returned the app's own front page,
  not the documentation. I removed my test container, volume and image afterwards.
- New `backend/tests/test_aud19_docs_and_container.py` (6 tests): production serves no docs and the three URLs are unset; unset and
  `development` still serve them; the Dockerfile creates the user and owns `/app`; the entrypoint drops root with `set -e`, has LF line
  endings and keeps one worker. The production-docs test and the three container tests failed before the change; the two development tests pass either way.
- Full SQLite suite: **1721 passed, 60 skipped, 0 failed**.

## Not changed / notes
- After deploy, in production, a browser asking for `/docs` gets the app's front page (the single-page-app fallback), not a 404. That
  is a front page, not the documentation.
- The image still starts as root for the first moment (to fix the volume's ownership); the server process is not root.
- Other platforms that cannot run `setpriv` or start as root would need a different entrypoint. I tested Docker only, not a Railway deploy.
- I did not add a `HEALTHCHECK`, a read-only file system or capability drops.
