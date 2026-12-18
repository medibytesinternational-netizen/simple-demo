# AUD-04 remediation report: vulnerable dependencies

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What changed
| Package | Before | After | Where |
|---|---|---|---|
| pypdf | 5.1.0 (67 advisories) | **6.21.4** | `backend/requirements.txt` |
| starlette | 0.41.3 (7), came with fastapi | **1.3.1**, now pinned on its own line | `backend/requirements.txt` |
| fastapi | 0.115.6 | **0.163.2** (the newest release that accepts starlette 1.3.1) | `backend/requirements.txt` |
| python-multipart | 0.0.20 (6) | **0.0.31** | `backend/requirements.txt` |
| python-dotenv | 1.0.1 (1) | **1.2.2** | `backend/requirements.txt` |
| react-router-dom | 6.30.6 (2, one high) | **^7.18.7** (installs 7.18.7) | `frontend/package.json`, `package-lock.json` |

Each version is the first one the audit listed as fully fixed. pydantic stays at 2.10.4 and uvicorn at 0.34.0; both still work.

## One code change the upgrade forced
FastAPI 0.163 no longer lists included routes in `app.routes`. `main.py::_is_system_route` read that list to
decide which routes the hospital system link (X-System-Id plus secret) may call. After the upgrade it found
none, so the link got 401 on its own route (`test_the_system_link_acts_only_on_its_own_routes` failed).
It failed closed, so nothing was exposed, but the integration was broken.

Fix: `routes/__init__.py` now keeps the list `MODULE_ROUTERS` (the feature routers as written), and
`_is_system_route` reads it. The rule is the same: only routes whose `require(...)` is system-only match.
The system link still opens nothing else. No permission was loosened.

## Proof
- `pip-audit` on the full resolved set (53 packages): **0 vulnerabilities in anything the app ships**. The only hit is `pytest 8.3.4` (dev tool, not deployed).
- `npm audit --omit=dev`: **0 vulnerabilities** (was 2).
- New `backend/tests/test_aud04_dependencies.py` (11 tests): fails if any of the four libraries goes below its fixed version, in the install or in `requirements.txt`. It also checks the system-link route lookup finds `/api/integrations/outbox/retry` and no other route (`/api/patients`, `/api/audit`, `/api/health`, `/api/integrations/status`). All pass.
- Full SQLite suite on the upgraded set: **1363 passed, 60 skipped, 0 failed**. (The first run, with stop-on-first-failure, found the system-link failure above; after the fix there are no failures.)
- Frontend (react-router 7, in a scratch copy): `tsc -b` clean, `vite build` succeeds.
- Test speed on the old and new sets was the same (16 s for 49 tests on both). The full run took 91 minutes only because the machine was busy.

## How the router upgrade was checked
The app uses `BrowserRouter`, `Link`, `Navigate`, `useNavigate` and `useSearchParams`. It has no `redirect()`
calls, no data router, no server rendering, and no relative links under the `*` catch-all. Every
`navigate()` and `Navigate` target is a fixed role home or a launchpad item, not user input.

## Not done / risks
- **Frontend was built and type-checked only in a scratch copy.** I did not run `npm ci` in `frontend/` (two node processes are running, and I will not replace files under them). Run `npm ci` there before the next build. I did not click through the pages in a browser, so react-router 7 behaviour is not tested at runtime.
- **PostgreSQL suites not run** (Docker is stopped). Nothing in this change touches SQL or the database driver, but PG was not exercised on the new FastAPI/Starlette.
- **Reachability not checked.** The audit did not test which advisories this app can actually trigger; the upgrade removes them all regardless.
- **Existing virtualenv not changed.** The upgraded set was tested in a separate environment. Reinstall from `requirements.txt` wherever the app runs (the Dockerfile reads it).
- Dev-only, not touched: `pytest 8.3.4` (advisory fixed in 9.0.3), and frontend dev tools `vite 6.4.4` and `semver` (moderate, build-time only). FastAPI's test client now warns that `httpx2` is preferred; that is only a warning.
- Larger jumps than a patch: starlette 0.41 to 1.x and fastapi 0.115 to 0.163 are big version moves. The suite passes, but the app should get a manual smoke run (sign-in, upload, print) before release.

## Files changed
`backend/requirements.txt`, `backend/app/main.py` (`_is_system_route`), `backend/app/routes/__init__.py`, `frontend/package.json`, `frontend/package-lock.json`. New: `backend/tests/test_aud04_dependencies.py`.
