# Local-only demo sign-in: implementation report

Branch `feat/admin-tabs`. Nothing committed, pushed or opened as a PR. Written for: the team lead and developers reviewing the change.

## 1. What the existing code does (inspected first)
- Staff sign in with a password (`POST /api/auth/login`). The server keeps a signed cookie (`mb_session`) whose id is checked against a `user_sessions` row on every request (`services/auth.py`, `main.identity_middleware`).
- Only `MEDIBYTES_ENV=test` lets `X-User-Id` name a user, and that mode refuses to start outside pytest.
- The four roles are the starter accounts `u_meera` (Admin), `u_arjun` (Senior), `u_kiran` (Junior), `u_anita` (Nurse). On SQLite such an account has a `users` row only after a password is set.
- `VITE_DEMO_MODE` is the Netlify preview: no server, fixtures, a UI-only role menu. It is a different thing and was not changed. A frontend flag cannot bypass backend sign-in, so none is used here.

## 2. What was built
The server alone decides. `GET /api/auth/demo` says yes or no; `POST /api/auth/demo {"role": ...}` starts the **ordinary signed session** for one fixed account. There is no frontend flag at all: the sign-in page asks the server.

**Backend gate (`backend/app/local_demo.py`), every call, fail closed.** All of these must hold:
1. `LOCAL_DEMO_LOGIN=1` (off by default).
2. `MEDIBYTES_ENV` is exactly `development`. Empty, `test`, `production`, a typo, anything else: off.
3. The database is on this machine (SQLite, `localhost`, `127.0.0.1`).
4. No hosting-platform variable is set (Railway, Netlify, Vercel, Render, Fly, Cloud Run, Heroku, Kubernetes).
5. The request is addressed to `localhost`/`127.0.0.1`, comes from a loopback address, and carries no proxy header (`X-Forwarded-*`, `Forwarded`, `X-Real-IP`).

The browser can only send one of four keys (`admin`, `senior`, `junior`, `nurse`); anything else is refused (422) before the handler runs. The key is looked up in a fixed table of four accounts, and the account's role is re-checked against the table. A refusal says only "Local demo sign-in is not available", never why. At start-up the log says once whether it is on or why it is off.

**Nothing else is loosened.** The session is the normal one (revocable, 8 h, audited as sign-in / sign-out), so permissions, patient-access (404) rules, RLS and audit run unchanged. No password is set; password sign-in still refuses these accounts. A deactivated account is not revived (the session is refused). Switching role ends the old session (audited sign-out) and starts a new one. Needs the same `X-Requested-With` header as every write.

**Frontend.** Sign-in page: when the server says yes, the password form is replaced by four buttons ("Choose a demo role"; synthetic-data note). A "Switch demo role" menu in the top bar changes role with one click (full reload, open patient forgotten) next to the existing Sign out. Refresh keeps the session (cookie). Normal screen otherwise.

## 3. Turning it on and off
In `backend/.env` (never committed): `MEDIBYTES_ENV=development` and `LOCAL_DEMO_LOGIN=1`, restart the backend. To turn it off remove the line (or set 0) and restart. Documented in `backend/.env.example` (commented out) and the README. No production or deployment setting was changed; `.env` files were not read or modified.

## 4. Files changed
New: `backend/app/local_demo.py`, `backend/tests/test_local_demo_login.py`.
Edited: `backend/app/config.py` (one setting), `backend/app/main.py` (public path + start-up log line), `backend/app/routes/auth.py` (two routes), `backend/app/services/auth.py` (`ensure_staff_row`), `backend/.env.example`, `README.md`, `frontend/src/api.ts`, `frontend/src/components/SignIn.tsx`, `Chrome.tsx`, `Shell.tsx`. No schema, migration, dashboard or permission change.

## 5. Tests (real runs, SQLite)
- New file `test_local_demo_login.py`: **75 passed**. Covers: each of the four roles; the list of roles; switching (old session revoked); refresh keeps the session; sign-out; 9 unsupported roles and a missing role refused; `X-User-Id`, query and body fields cannot change the role; tampered cookie refused; CSRF header needed; refused for production, empty, test, staging, "dev" and a padded "Production "; refused with the flag off, with a remote database, on 5 hosting variables, and for 7 non-local request shapes (proxy headers, foreign Host, non-loopback client); the refusal text does not say why; no password is set and a deactivated account stays deactivated; password sign-in works with demo off and on; the 15-case permission and other-patient-404 table that the password sign-in uses, run through demo sessions; Admin/Nurse/Junior/Senior route permissions; audit rows for sign-in/sign-out.
- Proof the tests bite: with the gate disabled on purpose, 23 of them failed (file restored afterwards).
- **Full backend suite: 1840 passed, 0 failed, 60 skipped** (5 min 14 s; 1765 before + 75 new). The skips are the existing PostgreSQL-only tests.
- Frontend: `tsc --noEmit` clean; `vite build` passes, normal build and the preview build (`VITE_DEMO_MODE=true`).
- Real browser (headless Chrome, my own backend on port 8791 with a brand-new SQLite database): picker shows, no password field; Senior opens the Senior dashboard; refresh keeps it; menu switches to Nurse (My Shift), Junior (My Work), Admin (Hospital Dashboard); sign-out returns to the picker; no failed API calls. With the flag off: password form, and `POST /api/auth/demo` answers 403. Screenshots: `PR descriptions\role-dashboard-screenshots\demo-login-*.png`.

## 6. Not run / limitations
- Not run on PostgreSQL (no container started for this). The new code reads the same `users` and `user_sessions` tables as password sign-in, but on the clinical schema the starter accounts come from the seeded table, so `ensure_staff_row` does nothing there; unverified on PG.
- Running the backend in Docker keeps it off (the request is not loopback). Intended.
- The gate trusts the request's own address and headers; a proxy that strips its headers and rewrites Host to `localhost` on a developer machine with the flag set could not be told apart. That is the developer's own setup by definition.
- Anyone on the same computer can use the buttons while the flag is on; that is the feature. It never works for real patient data: it is refused for a production setting, a remote database or a hosting platform.
- Not committed. Passwords for the earlier temporary accounts are unrelated to this feature.
