# MediBytes ARD — working demo

A runnable demo of the MediBytes ARD concept: a GPT-4o drafting layer over a seeded patient timeline, deterministic safety rules, evidence-linked drafts, human-only writes, and a complete audit trail.

Synthetic data only. Not for clinical use. No claim is submitted and nothing is sent to a payer, laboratory, specialist or external system.

## Stack

- **Backend** — Python 3.13, FastAPI, SQLAlchemy, SQLite
- **Frontend** — React 18, Vite, TypeScript, React Query
- **Model** — OpenAI `gpt-4o` or Hugging Face Inference Providers, with a deterministic cached mode when no model key is present
- **Transcription** — MediBytes Transcription API, consent-gated and asynchronous

Most screens work without external credentials using deterministic cached drafts. Voice capture requires the MediBytes API base URL and an authorized bearer key in `MEDIBYTES_BASE_URL` and `MEDIBYTES_API_KEY`; the server keeps the key out of browser requests and uses it to upload audio and poll for a transcript.

## Quick start

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env    # add OPENAI_API_KEY and MediBytes server-side credentials as needed
.\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Then give each person who will sign in a password (once; see [Local test accounts](#local-test-accounts-four-roles) and [Sign-in and security settings](#sign-in-and-security-settings)).

### Local test accounts (four roles)

Four test accounts are defined in the application code (`backend/app/services/identity.py`), which fixes each user name and its role. A fresh local SQLite database does **not** contain their user records: `python -m app.set_password <user_id>` creates the local record for that account and sets its password. Every developer does this once on their own local database.

| Role | User name |
|---|---|
| Admin | `u_meera` |
| Senior Doctor | `u_arjun` |
| Junior Doctor | `u_kiran` |
| Nurse | `u_anita` |

**No passwords come with the code.** A password lives only in your own database (`backend/medibytes.db` unless `DATABASE_URL` says otherwise), as an Argon2id hash. Git never carries it, and a password set on one computer does not work on another or on Railway. Each person sets their own, from `backend/`, with the server running or not:

```powershell
.\.venv\Scripts\python -m app.set_password u_meera    # Admin
.\.venv\Scripts\python -m app.set_password u_arjun    # Senior Doctor
.\.venv\Scripts\python -m app.set_password u_kiran    # Junior Doctor
.\.venv\Scripts\python -m app.set_password u_anita    # Nurse
```

Each command asks for the password twice without showing it (at least 15 characters; an existing shorter password keeps working until it is changed) and ends with `Password set for u_...`. On SQLite the account's `users` row is created at that moment; before it, the name cannot sign in. Use a different password for each account and keep them in a password manager, never in a file in the repository, a chat or the command line. Running the command again replaces the password and signs that person out everywhere.

Then start the frontend (next step), open **http://localhost:5173**, and sign in through the form with each user name:

- **Admin** (`u_meera`): the hospital dashboard with New patient, Audit, Staff, Performance and Credits; patient pages are read-only and there is no Approve or Sign button.
- **Senior Doctor** (`u_arjun`): the clinical dashboard; can approve or reject drafts, sign discharges and order medicines; no Audit or Staff pages.
- **Junior Doctor** (`u_kiran`): drafts notes but cannot approve, sign discharges or order medicines; no Audit page.
- **Nurse** (`u_anita`): gives medicines and records readings; no drafting, approval or Audit page.

Sign out from the top bar after each one; the sign-in page returns. A role that opens a page it may not use (for example the Nurse at `/audit`) sees a "not for this role" page, and the server refuses the request too.

**Password sign-in and the one-click buttons are different things.** The form above is the normal sign-in and works everywhere. The optional "Login as ..." buttons under it ([Local demo sign-in](#sign-in-and-security-settings)) need no password, appear only with `LOCAL_DEMO_LOGIN=1` and `MEDIBYTES_ENV=development` in `backend/.env` on your own computer, and sign in as the same four accounts. A button can also create the account's local user record, but it never sets a password: for username and password sign-in, run `python -m app.set_password <user_id>` as above.

### 2. Frontend

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**.

### Production-style single server

```powershell
cd frontend
npm run build
cd ..\backend
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open **http://127.0.0.1:8000**. FastAPI serves the built React app.

### Deploy on Railway

The root `Dockerfile` builds the React app and serves it from FastAPI as one service; `railway.json` sets the health check (`/api/health`). Create a Railway service from this repo, mount a volume at `/data`, and set:

```env
MEDIBYTES_ENV=production
SESSION_SECRET=<at least 32 random characters>
SYSTEM_LINK_SECRET=<a different value, at least 32 random characters>
DATABASE_URL=sqlite:////data/medibytes.db
DEMO_SQLITE_OK=1
UPLOADS_DIR=/data/uploads
# OUTSIDE_AI_APPROVED=1   # see "Outside AI services" below: without it the two keys below do nothing in production
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o
LLM_MODE=auto
MEDIBYTES_BASE_URL=https://product-production-b091.up.railway.app
MEDIBYTES_API_KEY=your-authorized-key
MEDIBYTES_TIMEOUT_SECONDS=120
```

**This Railway service is a synthetic-data demo. It must never hold real patient data.** With `MEDIBYTES_ENV=production` the app refuses to start on SQLite, because SQLite has none of the database protections described below (no row-level security, no separate logins, no enforced audit). `DEMO_SQLITE_OK=1` is the explicit statement that this deployment is a demo; leave it out and use PostgreSQL for anything real. Keep it at one replica and one uvicorn worker, as the Dockerfile runs it (SQLite has a single writer; the sign-in throttle itself is kept in the database and shared). Leave `VITE_DEMO_MODE` unset; it is only for the Netlify preview. Before staff can sign in, set their passwords from the service's shell (next section).

Uploaded documents, signed notes and intake recordings are stored in the database (table `stored_files`), not on disk. `UPLOADS_DIR` is only read at start-up: any file still in that folder from before this change is copied into the database once (it is safe to restart; nothing is overwritten). After a deploy has started once, check the documents open, then the folder can be deleted and `UPLOADS_DIR` removed.

### Outside AI services

In live mode the app sends patient text, scanned reports and consultation audio to OpenAI or Hugging Face (notes, document and intake reading) and audio to the MediBytes transcription service. With `MEDIBYTES_ENV=production` all three are **off** until `OUTSIDE_AI_APPROVED=1` is set. Setting it states that the hospital has an agreement covering that use; the app cannot check this. While it is off, notes and documents use the built-in readers, audio transcription answers 503 and sends nothing, and the start-up log says which keys are being ignored. Outside production nothing changes. Every call that is made adds an `outside_ai_call` entry to the audit trail (service, purpose, patient, size, outcome), never the text, file or audio.

## Sign-in and security settings

Staff sign in with a user name (their staff id, such as `u_arjun`, or their email if one is recorded) and a password. The server checks the password (Argon2id) and records the sign-in as a row in `user_sessions`; the signed cookie carries only a random session id, and every request is checked against that row and acts as that person, and the server enforces each role's permissions. Nothing is trusted from a header the browser can set.

**Sign-in pathways (all of them).** Every way into the app, and what protects it (ASVS 6.1.3, 6.3.4). There is no other route.

| Pathway | Who | Strength and controls |
| --- | --- | --- |
| Password | all staff | Argon2id, 15 to 1024 characters, context-word and breached-list checks; device-cookie throttle; one answer for unknown names (equal-cost check) |
| Password + authenticator code, backup code or passkey | per `MFA_MODE` and `MFA_REQUIRED_ROLES` | as above, plus TOTP (replay-proof), a single-use 120-bit backup code, or a passkey (second factor only, never instead of the password) |
| Admin reset code, then the password route | a staff member who forgot their password and has a second factor (others: the operator's code) | 32 random bytes, 15 minutes, single use, SHA-256 stored; sets a password only: an enrolled second factor is still asked for; ends every session |
| Admin authenticator reset, `python -m app.reset_mfa` | a staff member who lost their second factor | password re-entered in the last 5 minutes; 24-hour separation from a reset code; audited; ends every session |
| `python -m app.set_password` (server shell) | the operator, first set-up and recovery | needs server access; same password policy; ends every session; **the operator chooses the password** (ASVS 6.4.1 / 6.4.6): with `SET_PASSWORD_BOOTSTRAP_ONLY=1` only for the first Admin while nobody has a password |
| `python -m app.issue_reset_code` (server shell) | the operator, onboarding and recovery | the same one-time code as an Admin's; the person chooses their own password with it; audited as the operator |
| Local demo sign-in | developers, own computer only | no password and no second factor, so weaker on purpose: refused unless `LOCAL_DEMO_LOGIN=1`, `MEDIBYTES_ENV=development`, a local database, no hosting variables and a loopback request without proxy headers; synthetic data only |
| `X-User-Id` header | automated tests only | only with `MEDIBYTES_ENV=test`, which refuses to start outside pytest |
| Hospital system link | `sys_hms` (a system, not a person) | `X-System-Secret` matching `SYSTEM_LINK_SECRET`; three system routes only |

In production (D-AZ-05, D-AZ-07) the server refuses to start, and the operator commands refuse to run, unless MFA covers every role in `log` mode up to a deadline at most 14 days ahead (fixed in the database at the first start) or in `enforce` mode, with a valid `MFA_ENCRYPTION_KEY`, and `USER_NOTICES=on`; after the deadline MFA is enforced without a restart. See [docs/operations/mfa-and-notices-rollout.md](docs/operations/mfa-and-notices-rollout.md). The start-up log warns during the `log` stage and while breached-password screening is not enforced.

**Settings**

| Setting | Development (your computer) | Production |
| --- | --- | --- |
| `MEDIBYTES_ENV` | `development`, or empty when the database is on this computer | `production` (case and spaces are ignored) |
| `SESSION_SECRET` | optional: without it a random one is made at each start, so every restart (and `--reload`) signs everyone out | **required**, at least 32 characters |
| `SYSTEM_LINK_SECRET` | optional: without it the hospital system link's routes are refused | **required**, at least 32 characters, different from `SESSION_SECRET` |
| `SESSION_MAX_AGE_SECONDS` | default 28800 (8 hours) | the same unless the hospital decides otherwise |
| `SESSION_IDLE_SECONDS` | default 1800 (30 minutes, provisional pending clinical sign-off) | the same unless the hospital decides otherwise |
| `MFA_MODE`, `MFA_REQUIRED_ROLES` | `off`, none | all four roles; `log` with `MFA_LOG_UNTIL` (at most 14 days), then `enforce` (required in production) |
| `MFA_LOG_UNTIL` | unset | the last day of the `log` stage, `YYYY-MM-DD`; the first one is fixed in the database |
| `MFA_ENCRYPTION_KEY`, `MFA_ENCRYPTION_KEY_ID`, `MFA_ENCRYPTION_PREVIOUS_KEYS` | unset (needed once `MFA_MODE` is not `off`) | base64 of 32 random bytes, in the secret manager |
| `BREACHED_PASSWORDS_MODE`, `BREACHED_PASSWORDS_FILE` | `log`, no file | a list file the hospital approves; `enforce` once checked |
| `PASSWORD_CONTEXT_WORDS` | empty | the hospital's own words (name, wards, departments), comma separated, once the hospital supplies them |
| `TOTP_ACCEPT_PREVIOUS_STEP` | `1` (current and previous 30-second step) | `0` accepts the current step only (ASVS 6.5.5), if the lead decides so |
| `LEGACY_BACKUP_CODES_ACCEPTED` | `1` (older 16-character codes still work) | `0` refuses them (ASVS 6.5.2), once the lead sets the replacement date |
| `SET_PASSWORD_BOOTSTRAP_ONLY` | `0` | `1` limits `python -m app.set_password` to the first Admin (ASVS 6.4.1, 6.4.6), if the lead approves onboarding by reset code |
| `MFA_RESET_REQUIRES_IDENTITY_CHECK` | `0` (recorded when given) | `1` refuses an authenticator reset without it (ASVS 6.4.4), once the hospital approves the procedure |
| `RESET_CODE_REQUIRES_SECOND_FACTOR` | `1` (an Admin cannot issue a reset code for someone with no second factor; the operator does) | leave at `1` |
| `USER_NOTICES` | `off` | `on` (required in production); deploy only once the hospital's approval of the wording is documented |

If `MEDIBYTES_ENV` is empty and `DATABASE_URL` (or `MIGRATION_DATABASE_URL`) points at a database on another machine, the server refuses to start: a forgotten variable would otherwise give the weakest mode (cookie not marked Secure, random session key, demo reset allowed). Set `production`, or `development` to say a remote database is for development. SQLite files and `localhost` / `127.0.0.1` are treated as local.

Make each secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and keep it only in `backend/.env` or the deployment's secret settings, never in source control. The server refuses to start with an unknown `MEDIBYTES_ENV` value, with `MEDIBYTES_ENV=test` (see below), or in production without both secrets; the error names the missing setting, never a value. `MEDIBYTES_ENV=production` also marks the cookie `Secure` (so the site must be served over HTTPS) and blocks the demo workspace reset.

**First-run password setup.** The app creates no accounts and no passwords; until a person has one, they cannot sign in. Run this once per person, from `backend/`, against the same database the server uses:

```powershell
python -m app.set_password u_meera     # Admin
python -m app.set_password u_arjun     # Senior doctor
python -m app.set_password u_kiran     # Junior doctor
python -m app.set_password u_anita     # Nurse
```

It asks for the new password twice without showing it (at least 15, at most 1024 characters, under the same policy as every other way of setting one) and stores only its Argon2id hash; running it again replaces the password. Never pass a password on the command line or put one in a file. On Railway, run it in the service's shell (the container, where `DATABASE_URL` points at `/data/medibytes.db`), not on your own computer.

**Sessions.** A session lasts 8 hours from sign-in (provisional; `SESSION_MAX_AGE_SECONDS`), not extended by activity, then the next request shows the sign-in page again. It also ends after 30 minutes with no activity (provisional; `SESSION_IDLE_SECONDS`), checked on the server for every request and accurate to about a minute. Pages that refresh themselves in the background do not count as activity: the app marks a request sent when nobody has touched the page for a minute with `X-MediBytes-Background: 1`, and the server then checks the session without extending it. A consultation being recorded counts as activity, so a long recording is not lost at upload. An idle session is ended for good (its end time is brought forward), so raising the setting later does not revive it. Each session is a row in `user_sessions`, which stores only a SHA-256 hash of the session id, never the id itself, and no IP address or browser details. The session ends on the server, so any copy of the cookie stops working too, when the person **signs out**, when their password is changed (`python -m app.set_password` ends all of that person's sessions), or as soon as their account is deactivated (`users.is_active = false`). Sessions survive a server restart (with the same `SESSION_SECRET`) and the demo workspace reset. Ended sessions are deleted a week after they end, at start-up and at most once a day. The cookie is `HttpOnly` and `SameSite=Strict` (and `Secure` in production), and every change made with it must also carry the `X-Requested-With: MediBytes` header, which the app's own pages always send. Changing `SESSION_SECRET` ends every session at once.

**Your sessions.** "Your sign-in" in the header lists the person's own open sessions, this browser first: when each was signed into, when it was last active, when it ends at the latest, and how it was signed into (password, password + authenticator app, password + backup code). Nothing else is stored or shown: no IP address, browser details or device identifier. **Sign out** ends one other session and **Sign out all other sessions** ends the rest; both ask for the password again if it was not entered in the last five minutes, and neither can end the session in use (that is the normal sign out). Ended, expired and idle sessions are not listed. Each use is audited without any session id.

**Role changes.** There is no role editing in the app. The operator changes a role on the server with `python -m app.set_role <user_id> <role>` (roles: `doctor` for Admin, `senior_doctor`, `junior_doctor`, `nurse`). In one transaction it changes the `users` row, ends every session of that person and writes a `role_changed` audit entry with the old and new role; they sign in again and get the new role. This needs the clinical PostgreSQL schema, where the `users` table is the source of roles; elsewhere roles are the list in code (`identity.USERS`) and change with a deploy. In both cases each session records the role it was granted, and the role in force is checked on every request on every worker, so a session granted another role ends at its next request (`role_change`, audited as `sessions_revoked_role_change`). **Limitation:** a role changed directly in SQL is enforced the same way, but the change itself is not in the audit trail; use the command.

**Passkeys (second factor).** With `PASSKEYS_ENABLED=1` (and `MFA_MODE` `log` or `enforce`) staff can add a passkey under "Your sign-in" and use it after their password instead of an authenticator code. It is never a way to sign in without the password. Adding one asks for the password again and, once someone has an authenticator or a passkey, a current code or an unused backup code (used up); the first passkey also issues backup codes. By default a passkey must be a security key or a phone; one saved on the computer itself is refused, because ward computers are shared. The operator records an exception for a computer assigned to one person with their own Windows login: `python -m app.passkey_exception <user_id> allow --it-approver NAME --department-approver NAME --reason TEXT` (two different people, audited); `withdraw` removes that person's computer-stored passkeys and ends their sessions. The browser reports the kind of passkey and attestation is `none`, so this is a recorded policy the server checks, not a guarantee about the hardware. Challenges are single-use and last five minutes; a wrong passkey counts in the same sign-in throttle as a wrong code. A signed response whose counter goes backwards (a sign the passkey was copied) is refused and blocks that passkey for review; the Admin's "Reset authenticator and passkeys" (or `python -m app.reset_mfa <user_id>`) removes all of the person's passkeys, authenticator and backup codes and ends their sessions, under the same 24-hour separation rule. Removing one's own passkey asks for the password again and signs out one's other sessions; removing the last second factor (no authenticator app, no other passkey) also needs a backup code, a current authenticator code or that passkey itself. `WEBAUTHN_RP_ID` and `WEBAUTHN_ORIGINS` must name the approved host; they are never read from a request, and start-up refuses shared hosting names such as `up.railway.app` (a site's own full name under one is allowed only as exactly that host). A passkey only works for the RP ID it was made for: **changing the domain later means everyone registers their passkeys again.**

**Suspicious-login alerts (Phase 4, log only).** Ten failed sign-ins for one name in 15 minutes, failures for 20 different names in 10 minutes (password spraying), five wrong second-factor attempts for one account in 10 minutes, every passkey counter rollback and every break-glass write an `"event":"alert"` line on the `medibytes.security` log (standard error), once per rule and window across all workers. They never block, lock or notify anyone; forward them to a SIEM from the platform's log collector. The thresholds are provisional `SECURITY_ALERT_*` settings (0 turns a rule off). See the Phase 4 report for the format and forwarding examples.

**Password pepper (Phase 4, off by default).** With `PASSWORD_PEPPER_KEY` set (base64 of 32 bytes, kept and backed up like `MFA_ENCRYPTION_KEY`), each stored Argon2id hash is encrypted under that key and bound to its account, so a copy of the database alone cannot be attacked offline. `python -m app.password_pepper seal` seals every existing hash at once (no password needed), `status` counts them, and `unseal` restores the original hashes (the way back). Rotation: new key and id, old key in `PASSWORD_PEPPER_PREVIOUS_KEYS`, run `seal`, then retire the old key. `PASSWORD_PEPPER_REQUIRED=1` refuses to start without the key. **Losing the key means every password needs an Admin reset code**: back it up offline before switching on.

**Care-team access (Phase 4, log only, off by default).** With `CARE_TEAM_MODE=log`, each request that names a patient, made by a role in `CARE_TEAM_ROLES`, is checked against care-team assignments (patient, encounter, or ward with an active stay; time-limited cross-cover) and break-glass. A would-be denial is recorded for the Admin's review (`GET /api/care-team/review`), and **nobody is refused**. Break-glass (`POST /api/care-team/break-glass/{patient_id}` with a reason) is audited and alerted. Assignments are loaded with `python -m app.care_team assign|revoke` until the clinical lead decides who assigns in the app. There is no enforcing mode until clinical approval. Unusual break-glass frequency can alert (log only): `SECURITY_ALERT_BREAK_GLASS_COUNT` (off at 0; agreed value 3) within `SECURITY_ALERT_BREAK_GLASS_WINDOW_SECONDS` (86400).

**Alert delivery limits (N1, N2).** Every raw security event is written to the `medibytes.security` log first. Counting alerts run on one background thread per process: repeats for one account within a second are merged, at most 10,000 entries wait, a database failure is retried three times, and any count that is dropped (queue full or retries used up) is reported as an `alert_events_dropped` alert (at most once a minute, no subjects). Pending counts are in memory and are lost if the process stops. A patient read the trail could not record is logged as `read_trail_failed` (account and error class only) and raises a `read_trail_failures` alert (`SECURITY_ALERT_READ_TRAIL_FAILURES`, provisional 1 in `SECURITY_ALERT_READ_TRAIL_WINDOW_SECONDS` 300). These are log lines: a SIEM or log collector must be configured to pick them up and notify someone. That is not set up or verified here. Load test: `python backend/tools/load_patient_reads.py --help`.

**Tasks by user id (AZ-10).** `POST /api/tasks` and `POST /api/tasks/{id}/assign` accept `assignee_user_id`: an active staff member of this hospital, whose name and role are taken from the staff directory (a different name or role in the same request is refused). A name outside the directory (a pharmacist, say) is still accepted as before. Who may work a task is unchanged: by role. The Tasks page lists assignees from `GET /api/task-assignees` (task managers only): the id, name and role of this hospital's active staff in the task roles; the full staff directory stays Admin-only.

**Password re-entry before clinical signing (D-AZ-14, off).** With `REAUTH_CLINICAL_SIGNING=on`, signing a discharge summary (approving an F9 draft) and `POST /api/medications/orders` need the password re-entered in the last 5 minutes, after the usual role check; the app already asks for it. Off until clinical approval is recorded.

**Patient read trail and break-glass review (authorization Phase 5: AZ-05, AZ-06; D-AZ-09, D-AZ-15).** Every staff request that names a patient (path `{patient_id}` or `X-Patient-Id`) adds one `patient_reads` row per person, patient, route template and minute, with the break-glass declaration in force (migration 0021). The application login may only add rows (SELECT and INSERT; production refuses a login that could change or delete them), nothing deletes them, a purge of a patient keeps them, and no IP address or User-Agent is stored; retention waits for the hospital's policy. Recording never blocks a request: a failure is logged as `read_trail_failed` without the patient. `GET /api/care-team/review` also lists every break-glass declaration with the reads made under it, flagged `overdue` when not reviewed within 24 hours; the Admin marks one reviewed with `POST /api/care-team/break-glass/{id}/review` (audited, once, never by its declarer). Care-team enforcement (AZ-01) is deferred until assignment data, a pilot and clinical approval.

**Cookie names in production.** With `MEDIBYTES_ENV=production` the session cookie is `__Host-mb_session` and the trusted-browser cookie is `__Secure-mb_device`. Browsers accept a `__Host-` cookie only with `Secure`, `Path=/` and no `Domain`, so no other site on a sibling subdomain can set or replace it; the trusted-browser cookie keeps its narrow path (`/api/auth/login`), which `__Host-` does not allow, so it uses `__Secure-`. Both stay `HttpOnly` and `SameSite=Strict`. The names are fixed at start-up from `MEDIBYTES_ENV`, never from a request. Anywhere else, including `http://localhost`, the plain names `mb_session` and `mb_device` are used, because browsers refuse prefixed cookies without HTTPS. In production the old names are never read. **Deploying this signs everyone out once**: each person signs in again, and every browser loses its trusted-browser status, so until each browser is trusted again its sign-ins get the stricter limits for an unknown browser. A sign-in that is waiting for its authenticator code has to start again. Announce the change and deploy at a quiet time such as a shift change. **Rollback** means deploying the previous version, which signs everyone out once more; no data changes either way.

**Sign-in throttling.** Sign-in follows OWASP's device-cookie protocol, so someone guessing a staff member's password cannot lock that person out of their own browser. After a successful sign-in the browser gets an `mb_device` cookie: signed with `SESSION_SECRET`, holding a random value per account signed in there (up to 10 accounts on a shared computer), `HttpOnly`, `SameSite=Strict`, `Secure` in production, sent only to the sign-in route, and valid for 30 days after the last sign-in there (provisional). It never replaces the password. After 5 failed sign-ins for one user name from browsers without that cookie, within 15 minutes, sign-in for that name from such browsers pauses for 60 seconds, doubling with each further failure up to 15 minutes; the answer is the same whether or not the account exists. A browser with a valid cookie for that account is not affected by that pause and has its own count of 5. A successful sign-in clears only the count it used, so the real user signing in does not lift an attacker's pause. There is no per-address limit: behind Railway's proxy every request comes from the same address, and a hospital's staff share one public address anyway, so no `FORWARDED_ALLOW_IPS` setting is needed or used. At most 4 password checks run at once for browsers without a cookie, with 2 more kept for browsers that have one. The limits (provisional) can be changed with `LOGIN_MAX_FAILURES_PER_ACCOUNT`, `LOGIN_MAX_FAILURES_PER_DEVICE`, `LOGIN_COOLDOWN_SECONDS` and `LOGIN_MAX_CONCURRENT_HASHES`. Counts are kept in the `login_throttle` table (migration 0014), so every worker and replica shares them and they survive a restart; each failure is one atomic conditional update. The table holds keyed hashes of the names (HMAC with `SESSION_SECRET`), never what was typed, so every worker needs the same `SESSION_SECRET`. Only the cap on password checks running at once is per process. A wrong authenticator code, a wrong current password and a wrong reset code are counted the same way.

**Passwords.** Passwords are normalised (Unicode NFKC) before they are hashed or checked, so the same password typed on any keyboard works. A password stored with older Argon2 settings, or before normalisation, is re-hashed at its owner's next successful sign-in. Staff change their own password from **Your sign-in** in the header (`POST /api/auth/password`, current password required); their other sessions end, this one stays. Someone who forgot their password asks an Admin for a one-time **reset code** (Doctors & Staff → Sign-in help): 32 random bytes, valid 15 minutes, single use, only its SHA-256 stored, handed over in person and typed on the sign-in page under "Use a reset code"; using it ends all of that person's sessions. There is no e-mail reset. Every new password is screened against an offline breached-password list when `BREACHED_PASSWORDS_FILE` names one (a sorted file of SHA-1 hashes, the Have I Been Pwned download format; nothing is sent anywhere): `BREACHED_PASSWORDS_MODE=log` (default) accepts a match and writes a security event, `enforce` refuses it, `off` skips the check. No list ships with the app; build the file from the lists the hospital approves with `python -m app.build_password_list OUT --plain common.txt --sha1 pwned-sorted.txt` (common passwords shorter than 15 characters are left out, since they are refused anyway). Start-up refuses a configured file that is missing; if it becomes unreadable later, `enforce` refuses every new password (nothing is set and a reset code is not spent) until it is fixed, and `log` only reports it. A new password is also refused when, with the product name, the person's own user id and name, and the words in `PASSWORD_CONTEXT_WORDS` taken out (any case), fewer than 15 characters are left; a long passphrase that contains one of those words is accepted.

**Two-step sign-in.** An authenticator app (TOTP, RFC 6238: 6 digits, 30 seconds, the current and previous step accepted, a code never accepted twice) plus 10 single-use backup codes (15 random bytes each, 120 bits, shown as 24 characters; only their SHA-256 is stored; codes issued before this change had 16 characters and keep working until used or replaced). `MFA_MODE=off` (default) asks nobody; `log` asks anyone who set it up and writes a security event when someone in `MFA_REQUIRED_ROLES` signs in without it; `enforce` makes those roles set it up at their next sign-in. Roll out by role: `MFA_REQUIRED_ROLES=doctor` (Admin) first, then add `senior_doctor`, then the rest. Seeds are encrypted with `MFA_ENCRYPTION_KEY` (same format and rotation as `FILE_ENCRYPTION_KEY`; required when the mode is not `off`, and the same key must be used by every worker and kept as long as the seeds). Replacing an authenticator that is already set up ("Move to a new phone") or making new backup codes needs both the password re-entered in the last 5 minutes and a current code from that authenticator or an unused backup code; the code is used up, wrong codes are throttled like sign-in, and first-time set-up needs only the password. A lost phone: sign in with a backup code, or an Admin resets the authenticator (Sign-in help), which ends every session of that person; an Admin locked out has the server operator run `python -m app.reset_mfa <user_id>`, which resets the authenticator only; a forgotten password is set by the operator with `python -m app.set_password <user_id>`. No SMS codes.

**Onboarding without choosing anyone's password.** `python -m app.issue_reset_code <user_id>` prints a one-time reset code (the same as an Admin's: 15 minutes, single use, only its hash stored) for the operator to hand over in person; the person sets their own password with it under "Use a reset code". With `SET_PASSWORD_BOOTSTRAP_ONLY=1`, `python -m app.set_password` only sets the first Admin's password while nobody has one, and refuses everything else before asking for a password.

**Identity check at an authenticator reset.** The Admin's "Reset authenticator and passkeys" asks how the person's identity was confirmed (for example: in person, hospital ID badge checked; never an ID number), and `python -m app.reset_mfa <user_id> --identity-check "..."` takes the same. It is kept in the `mfa_reset` audit entry (10 to 300 characters). `MFA_RESET_REQUIRES_IDENTITY_CHECK=1` refuses a reset without it.

**Sign-in security notices (off by default).** With `USER_NOTICES=on`, each person sees a notice on their own pages after their password was changed or reset, a reset code was issued for them, their authenticator, backup codes or passkeys changed or were reset, a passkey was blocked, or someone failed to sign in with their user name, or had their password right but the second step wrong. Each notice says who acted (them, an Admin, the server operator) and when. Failed attempts add to one notice with a count. Only the person it is about can see or dismiss it (`GET /api/auth/notices`, `POST /api/auth/notices/dismiss`); on PostgreSQL the table has forced row-level security (migration 0019). Notices about failed attempts are written off the request on the security-alert thread, so a failed write never changes a sign-in. No address or browser detail is shown, because none is stored. The wording is provisional until the hospital approves it.

**Admin separation of duties.** The same Admin cannot both reset a person's authenticator and issue that person a password reset code within 24 hours, in either order: the second step is refused (403) and an `admin_separation_refused` security event names the person and the Admin who tried. Repeating the same step is allowed. Another Admin, or the server operator, does the other step. On the server, `python -m app.reset_mfa <user_id>` resets the authenticator only (it never changes a password), and `python -m app.set_password <user_id>` sets a new password only (it never touches the authenticator); Admin-to-Admin recovery follows the same rule. For someone with no second factor a reset code alone would be enough to sign in as them, so an Admin cannot issue one (403, `admin_separation_refused`): that is everyone while `MFA_MODE=off`, and anyone who has not enrolled. The server operator issues it with `python -m app.issue_reset_code <user_id>`. `RESET_CODE_REQUIRES_SECOND_FACTOR=0` switches this rule off.

**High-risk Admin actions.** Workspace reset, buying credits, issuing a reset code and resetting an authenticator, and setting up an authenticator or new backup codes for oneself, need the password re-entered in the last 5 minutes (replacing an existing authenticator or making new backup codes also needs a current code, see Two-step sign-in) (`POST /api/auth/reauth`). It is recorded on the server-side session row, so it applies to that session only; the app asks for it when needed.

**Browser cache.** Every `/api/` response carries `Cache-Control: no-store`, and signing out sends `Clear-Site-Data: "cache"`; the app also forgets the open patient and its recent-patient list on sign-out. Display choices (theme, sidebar, tour) are kept.

**Security events.** Failed sign-ins (401), throttled sign-ins (429) and a busy sign-in (503) are written to standard error as one JSON line each on the `medibytes.security` logger, for the hosting platform's log collection. They are not in the audit trail (which records successful sign-in, sign-out and password change only). An entry has the time, event, status, hospital, a keyed fingerprint of the user name (never the name as typed), the account id when the name is a real account, whether the browser is trusted, and the request id. It never holds a password, cookie, session id or patient data. A throttled or busy event for one name is written at most once a minute, with a count of the repeats left out.

**Local demo sign-in (your own computer only).** To skip typing passwords while developing, add `LOCAL_DEMO_LOGIN=1` to `backend/.env`, with `MEDIBYTES_ENV=development`, and restart the backend. The sign-in page then shows four buttons (Login as Admin, Senior Doctor, Junior Doctor, Nurse) under the password form, which stays usable, and a role menu in the top bar switches roles without signing out. It is the ordinary signed session, so every permission, patient-access rule and audit entry still applies; no password is set. The server decides, on every call, and refuses unless all of these hold: the flag is `1`, `MEDIBYTES_ENV` is exactly `development` (empty, `test`, `production` or anything else is off), the database is on this machine, no hosting-platform variable (Railway, Netlify, Vercel, ...) is set, and the request comes from `localhost` with no proxy headers. Use synthetic data only. Remove the line and restart to turn it off. It is separate from the Netlify preview (`VITE_DEMO_MODE`), which needs no backend. Not run in a container: the request then does not come from loopback, so it stays off.

**Test mode.** The automated tests set `MEDIBYTES_ENV=test`, which lets a request name its acting user with an `X-User-Id` header instead of signing in. The server refuses to start in test mode unless it is running under pytest, so it cannot be switched on for a real deployment.

**Hospital system link.** The system-only routes (`/api/ingest/fhir`, `/api/integrations/outbox/retry`, `/api/alerts/evaluate`) need `X-System-Id: sys_hms` and `X-System-Secret` matching `SYSTEM_LINK_SECRET`; a signed-in person cannot use them without the secret.

**Patient-level checks.** Every record opened, changed or printed by its id (drafts, alerts, referrals, tasks, discharge print, document and investigation requests, lab review, timeline events) must belong to the patient who is open, otherwise the answer is `404 <Record> not found`, word for word the answer for an id that does not exist, so ids cannot be probed; a consultation named with `encounter_id` must be that patient's too. Role permissions are unchanged and checked first (a role without the permission still gets 403). The discharge print route serves only a signed F9 discharge summary. On PostgreSQL the lookup is also keyed on the hospital, so another hospital's record is never found. **Limitation:** the open patient is named by the `X-Patient-Id` header, which the browser controls, and any signed-in user may open any registered patient. These checks stop an action landing on the wrong patient and stop id probing; they do **not** make a patient's record confidential to a care team, which would need a separate rule (such as an assignment table) and a product decision. They do not by themselves isolate hospitals in list queries: that is the database's row-level security, below.

**Authorization policy and refusals.** Every authorization decision goes through `backend/app/services/policy.py`, which reads the permission table (`PERMISSIONS` in `services/identity.py`); `require(action)` on a route and the checks inside handlers both use it. Each refusal (403, or 404 for another patient's record) writes one `access_denied` security event with the account, role, action, rule and route template only (never a name, patient id, message or the request's own path), at most once a minute per account, rule, action and route. `backend/tests/test_route_authorization.py` lists every API route: a new route without `require(...)` fails until it is given one or listed with its reason.

**Billing and infrastructure data.** Billing belongs to `revenue_work` (the Admin). Without it the server removes the dashboards' claim block, revenue-at-risk and leakage figures and claim-gap counts (`/api/dashboard`, `/api/hospital/dashboard`), leaves billing drafts (F12, F13) out of `/api/drafts` and `/api/notes/latest`, leaves their approved events (`claim_review`, `revenue_review`) off the timeline and answers `404 Event not found` / `404 Draft not found` for them by id. `/api/credits` shows the usage ledger only to the Admin. Infrastructure and the staff directory are Admin-only: `/api/integrations/status` (link health, outbound queue, host) needs `view_insights` and `/api/users` needs `manage_accounts`; no clinical screen reads either. `GET /api/care-team/review` needs `review_care_team` (Admin only). Following the D-AZ-12 decisions (summarised in `docs/reports/security/MediBytes_Authorization_Phase_7_Final_Security_Review.md`, Section 3), the Admin no longer holds `progress_report` or `upload_document` (registration uploads still go through `/api/intake/document`), and every F9 discharge-summary draft, from `/api/discharge/generate` or `/api/notes/transcribe` and `/api/notes/generate`, needs `discharge_draft`; `discharge_report` covers only the printed form, `/api/discharge/report`.

**Database logins and row-level security (PostgreSQL).** Every tenant table, and `tenants` itself, has row-level security enabled and forced: a login sees and writes only the rows of the hospital the transaction names (`app.tenant_id`, set at the start of every transaction); a missing or unknown hospital sees and writes nothing. All of this comes with the clinical schema (`CLINICAL_PG_SCHEMA`, on by default for PostgreSQL), so `MEDIBYTES_ENV=production` refuses to start on PostgreSQL with `CLINICAL_PG_SCHEMA=0`; there is no override. This only holds if the login the app uses cannot bypass it, so the app must **not** run as a superuser, as a `BYPASSRLS` login, or as the owner of the tables. Use two logins, named `medibytes_migrator` (the owner: migrations and the tenant row; `MIGRATION_DATABASE_URL`) and `medibytes_app` (the runtime login; `DATABASE_URL`). **The deployment administrator generates and manages their passwords; they are never committed, put in a file in the repository, or logged.** Create the runtime login with `python -m app.provision_db_role medibytes_app` (run it with `MIGRATION_DATABASE_URL` set to a login that can create roles; it asks for the password twice and never prints it) and run it again after a migration adds a table. **The production login has no DELETE or TRUNCATE.** The demo reset, the demo seed, the legacy purge and the other delete paths need a separate demo login (`python -m app.provision_db_role medibytes_app_demo --allow-delete`, for a demo database only); on a production login the reset button answers 403, a first start does not seed the demo, and ended sign-in sessions (already invalid) are removed with `python -m app.purge_ended_sessions` as the owner. With `MEDIBYTES_ENV=production` on PostgreSQL the app refuses to start without `MIGRATION_DATABASE_URL` (a different login), and refuses to start if its login is a superuser, can bypass row-level security, owns tables, can DELETE or TRUNCATE, or if any tenant table or `tenants` is not secured; elsewhere it logs a warning. Four reference tables have no hospital column and are readable by every hospital's login, because they hold only shared vocabulary and rules (concepts, concept aliases, concept relations such as drug classes and interactions, contradiction rules), never a patient, user, visit or hospital value; the logins cannot write them, and a test fails if a patient-specific column is added to them. SQLite (development, and the synthetic-data Railway demo, which needs `DEMO_SQLITE_OK=1` in production) has no row-level security: there each hospital is its own database file. `backend/tests/test_phase4_rls.py` proves all of this with real restricted logins; run it with `TEST_CLINICAL_SCHEMA=1` against PostgreSQL. The database cannot tell which patient a signed-in user may open.

**Audit integrity.** The audit trail is append-only and tamper-evident. (1) *The database refuses changes:* a trigger refuses `UPDATE` and `TRUNCATE` always, and `DELETE` unless the hospital is explicitly a demo (`tenants.environment = 'demo'` on PostgreSQL; a one-way marker table on SQLite, which has triggers but no `TRUNCATE`); a missing or unreadable hospital refuses the delete. The app login holds only `SELECT` and `INSERT` on `audit_entries` (the demo login also `DELETE`, never `UPDATE`). A new hospital's environment is set from `MEDIBYTES_ENV` (`production`, else `demo`) and an existing one is never flipped: if `MEDIBYTES_ENV` and the database disagree, the app refuses to start. To promote a demo database to production on purpose, run as the owner `UPDATE tenants SET environment = 'production' WHERE id = '<hospital>'` (PostgreSQL, with `app.tenant_id` set), or `UPDATE audit_guard SET environment = 'production'` (SQLite). (2) *A per-hospital SHA-256 hash chain* (`seq`, `prev_hash`, `row_hash`) links every entry written from now on, assigned under a lock so concurrent writers each get one place. Entries written before the chain are **legacy, unchained history**: they are not rewritten or backfilled; the first chained entry carries a digest of them, so changing them later is detected too, but they are not protected entry by entry. (3) *Checking:* Admin-only `GET /api/audit/verify`, or `python -m app.audit_verify`, re-checks the whole chain and reports edits, deletions, reordering and gaps with the first broken entry. (4) *Checkpoints:* `python -m app.audit_verify --export FILE` (or Admin-only `GET /api/audit/checkpoint`) writes a head signed with `AUDIT_CHECKPOINT_KEY`; `--checkpoint FILE` later proves the chain still contains it, which catches a deleted tail or a rewritten history that the chain alone cannot. **Keep the key and the checkpoint files off this server and out of the repository** (the key is never stored in the database). New entries also record the signed-in user's id and the request's method, path and a random request id, never an IP address, user agent, password or cookie. Successful sign-in, sign-out and password changes are audited; failed sign-in attempts are not. Entries are kept indefinitely: there is no retention or deletion policy until one is approved. Limits: a database owner or superuser can rewrite the chain and every hash, so only a checkpoint kept elsewhere detects that; a SQLite file can be replaced wholesale. `backend/tests/test_phase5_audit.py` covers this on SQLite and PostgreSQL.

## Live GPT-4o and MediBytes transcription

Copy `backend/.env.example` to `backend/.env` and set:

```env
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o
LLM_MODE=auto
MEDIBYTES_BASE_URL=https://product-production-b091.up.railway.app
MEDIBYTES_API_KEY=your-authorized-key
MEDIBYTES_TIMEOUT_SECONDS=120
```

`LLM_MODE=auto` uses live GPT-4o when a key is present, otherwise cached drafts. Set `LLM_MODE=cached` to force deterministic drafts even with a key. MediBytes requires `Authorization: Bearer <key>` on every route except its health check. Set `MEDIBYTES_API_KEY` to a key issued by the MediBytes administrator; the MediBytes Railway service validates it against its server-side `MEDIBYTES_API_KEYS` setting. Keep the key in the ignored `backend/.env` or the app's secret environment settings, never in source control.

Audio is uploaded as multipart field `file` to `POST /api/v1/transcriptions`. The service returns `202` with a `job_id`, which the backend polls at `GET /api/v1/transcriptions/{job_id}`. Statuses are `queued`, `running`, `succeeded` and `failed`; on success the backend reads `transcript`, and on failure it shows `error`. A full queue returns `429`. The server-assigned `job_id` is stored against the app's own `audio_id`.

The API's `queued` and `running` statuses map directly to the app's local states. `succeeded` saves the transcript and creates the note; `failed` stores the API's error message and allows the recording to be retried.

Limits enforced by MediBytes, and checked here before the upload where possible: `.wav .flac .mp3 .m4a .ogg .webm` only (`.mp4` and `.aac` are refused), at most 25 MB, and between 0.25 seconds and 2 minutes of audio. Longer consultations come back as "longer than 2 minutes" and must be recorded in parts. The 2-minute limit cannot be checked locally, so it is reported after the upload.

MediBytes returns plain text only, so the app sorts the transcript into the six sections the hospital-format screens are built from (`present_illness`, `examination_findings`, `previous_diagnosis`, `plan_of_management`, `diet_instructions`, `general_instructions`), once per recording, in `services/note_structure.py`. The sections hold only the speaker's own sentences and a section that was not spoken stays empty. With a language-model key the model sorts the sentences, and its answer is rejected (and the cue-word sorter used instead) if it adds a word that was not spoken or leaves out a sentence; without a key, or on any failure, fixed cue words decide. Cue-word sorting is a demo-level shortcut and can misfile a sentence that mixes topics. Negations, doses and similar phrases are listed in `needs_review` for the clinician to check first.

The raw transcript, the sorted note and `needs_review` are stored with the job and the encounter's transcript event, and each screen's report is built from the note with the same template step as before (live LLM, or cached rules without a key). Fields the note cannot support, such as an admission ward or a referral unit chief, stay empty for clinician completion. OPD, admission, ward-round, progress-note, referral and intake audio share the same backend client. Speech recognition can mishear words that reverse meaning, such as "denies" or drug names, so every draft stays unapproved until a clinician reviews it. For new-patient intake, details the patient states aloud (name, age, allergies) pre-fill the registration form, and the OPD draft is created once the patient is registered.

The MediBytes API requires a bearer key, which this backend sends only from the server. Use a key issued for this service and configure it through secret settings; the key itself is never returned to the browser or included in logs.

Clinical timestamps use the hospital timezone (`Asia/Kolkata`). API timestamps without an offset are treated as hospital wall-clock times; timestamps with an offset are normalized to that timezone before storage and display. Date-only values stay dates and are not shifted through UTC. The server stamps new records in hospital time whatever its own timezone (a Railway container runs on UTC; no `TZ` setting is needed), and messages to the hospital system carry the `+05:30` offset. Records already stored are not changed.

F6 medication explanations are deterministic and are built from the recorded reconciliation discrepancies. The generated explanation does not call the language model or add medication details.

The header shows **Live GPT-4o** or **Cached demo**. Model, prompt version, latency and token counts are recorded in `llm_calls`; the UI shows them on every draft and in the audit log.

Do not commit `backend/.env` or credentials. The HIMS `OPENAI_API_KEY`, if configured, is independent of the credentials used by the MediBytes transcription service.

### Hugging Face language model (optional)

Add a Hugging Face token with Inference Providers permission to `backend/.env` as `HF_TOKEN`. With `LLM_PROVIDER=auto`, the app uses Hugging Face when no OpenAI key is set. `HF_MODEL` selects the chat model. Audio transcription always uses the MediBytes API.

## The 16 modules

| Module | Workspace | What the demo implements |
|---|---|---|
| F1 Ambient OPD documentation | Notes → Consultation | Consent-gated MediBytes transcription, status polling, encounter-scoped transcript event and evidence-linked draft |
| F2 AI-assisted admission | Notes → Admission | Voice transcript sorted into six sections and mapped to the admission form; unsupported fields stay blank for clinician completion, with an allergy verification gate |
| F3 Interdisciplinary handover | Notes → Round | Patient-specific dictation, round report, editable role-based task proposals with urgency, nursing-chart entries, doctor-approved assignment to staff queues |
| F4 Daily progress notes | Notes → Progress | Voice note is mapped to a progress draft, reviewed, and signed by a clinician |
| F5 Clinical Guardrail | Safety → Alerts | Rules R1–R6 over drugs, labs, contradicting notes and unresolved actions, with evidence |
| F6 Medication reconciliation | Safety → Medication reconciliation | Home vs current dose/route/frequency/indication, field-level differences and record-derived explanation |
| F7 ICU flow sheets | Notes → ICU chart | Device readings with units, timestamps and source; missing sections stay missing |
| F8 Medical OCR | Documents → Inbound | Original report beside extraction, confidence per field, human confirmation before commit |
| F9 Discharge summary | Discharge | Stay assembled from documented events, deterministic medication list, safety flags, lock |
| F10 Investigation/radiology forms | Documents → Requisition | Structured request with indication, diagnosis and allergies carried forward to verify |
| F11 Smart referrals | Notes → Referral | Drafted history and specific question, queue/acknowledge/specialist response tracking |
| F12 Insurance/TPA documentation | Revenue → Claim pack | Checklist, contradictions, TPA review state, underbilled and unsupported items, review-only HTML |
| F13 Revenue-leakage detection | Revenue → Leakage | Documented procedures vs charges; unbilled, underbilled and unsupported findings |
| F14 Hospital dashboard | Dashboard | Cross-patient queues, ward load, claim posture, discrepancies, audit and honesty panel |
| F15 Task/escalation engine | Tasks | Create, assign, acknowledge, start, complete, escalate and run an escalation sweep |
| F16 Unified patient timeline | Timeline | Append-only events, current-state projection, provenance and raw payload |

Two support views are deliberately not counted as PRD modules: **Notes → Labs (support)** for reviewing results, and **Documents → Follow-up (support)** for the outbound-document support workflow.

## Guardrails that are implemented

1. **The timeline is the source of truth.** Features read approved events through a whitelisted context slice. Drafts are not clinical state until approved.
2. **Rules decide, the model phrases.** R1–R6 are deterministic Python. The model cannot create or raise an alert.
3. **Every claim carries evidence.** Drafts cite `evt_` event ids and `seg_` transcript segment ids. The gateway checks unknown ids and re-prompts once in live mode; the UI shows a “No source” chip for unsourced claims.
4. **Human approval is the only write path.** `/api/drafts/{id}/approve` is the single commit endpoint for notes, requests, referrals, discharge and revenue reviews. Rejection requires a reason.
5. **Every write is audited.** Draft creation, edits, approvals, rejections, alert dismissal, lab review, OCR confirmation, task changes, referral transitions, transcription and claim preparation create `audit_entries`.
6. **F1 and F3 audio consent is explicit.** Audio cannot be transcribed until a human records `consultation_capture` consent for the active encounter. The model cannot record consent.
7. **F2 allergies are verified by a human.** Approval is blocked until the documented allergy is confirmed or corrected.
8. **F3 uses proposed tasks and proposed nursing entries.** The doctor reviews each task's wording, role and priority. Approving the report does not create tasks; approving selected tasks assigns them to a Junior Doctor, Senior Doctor or Nurse queue. Explicit urgent, critical and stat dictation is carried into task priority. Nursing entries become a separate nursing-chart event on note approval.
9. **F4 refuses to invent gaps.** Missing examination/plan sections stay visibly empty and signing stays blocked until a clinician documents them in the dedicated editor. That text is attributed to the clinician, not to the transcript.
10. **F5 dismissal needs a reason.** “Dismiss” is not a one-click mute.
11. **F8 keeps the source beside the value.** Low-confidence fields need human confirmation before commit. PDF text-layer extraction is supported; scanned PDFs without a text layer fall back honestly.
12. **F9 medication list is deterministic.** The model writes the narrative; code assembles discharge medications from active orders and flags active orders carrying open safety alerts. Narrative and follow-up claims without a source id are dropped before review, so an invented follow-up cannot be signed.
13. **F10 and F11 “send/export” do not transmit.** They are audited demo status transitions only.
14. **Revenue is review-only.** No submission, no charge, no payer connection. F12/F13 are review queues for a human.

### Seeded safety cases

- R1: metformin active with eGFR 22
- R2: flucloxacillin active with documented penicillin allergy
- R3: creatinine 2.9 mg/dL unreviewed and abnormal
- R4: warfarin + ibuprofen both active
- R5: allergy record contradicts a nursing note
- R6: unresolved plan action to hold metformin

### Seeded revenue cases

- Missing pre-authorization approval
- Wound debridement documented but not billed
- Physiotherapy billed with no supporting documentation
- IV antibiotics and physiotherapy seeded below expected amount
- Clinical contradictions on allergy documentation, metformin hold and IV antibiotic support
- Signing the discharge summary removes one required-document gap; pre-authorization remains

## Ten-minute demo path

1. **Timeline (F16)** — show the append-only record, current-state projection and source inspection.
2. **Notes → Consultation (F1)** — record consent, paste the seeded transcript or use a recorded WAV, generate, inspect evidence, approve.
3. **Safety (F5)** — show the six deterministic rules. Dismiss one with a reason; show the audit trail.
4. **Notes → Admission (F2)** — generate, verify the penicillin allergy as a human action, approve. Proposed orders stay drafts.
5. **Notes → Round (F3)** — generate, approve the note, inspect the nursing-chart entries, then accept selected tasks.
6. **Notes → Progress (F4)** — generate, show that missing exam/plan stay empty and signing is blocked, document both in the clinician-authored editor, then sign.
7. **Documents → Inbound (F8)** — open the seeded scan, confirm the low-confidence potassium, commit the results.
8. **Notes → ICU chart (F7)** — assemble the flow sheet from device readings; show units, timestamps and “not documented”.
9. **Notes → Referral (F11)** — draft a nephrology referral, approve, mark acknowledged, record the specialist response.
10. **Documents → Requisition (F10)** — draft the renal request, approve it and use the demo-only export state.
11. **Discharge (F9)** — generate and sign. The encounter locks; the signed summary removes one claim gap.
12. **Revenue (F12/F13)** — prepare the review pack, show contradictions/TPA state/underbilling, approve the explanation, then open Leakage and approve the findings.
13. **Tasks (F15)** — create, assign, acknowledge, start, complete and escalate work.
14. **Dashboard (F14)** — show hospital-scoped queues, ward load, claim posture and the honesty panel.

## Reset

The header **Demo** menu has two resets:

- **Fresh start** — demographics and allergy only; empty timeline.
- **Rehearsal data** — full seeded admission, ICU stay, labs, meds, alerts, tasks, documents, cohorts, bill and claim gaps.

Resetting replaces the SQLite database contents. Audit entries are reset too. The visible demo clock starts at 09:00 on 20 Oct 2026 and advances with real elapsed time, so new writes and overdue tasks stay consistent with the seed.

## Project layout

```text
backend/
  app/
    api.py              FastAPI routes
    modules.py          F1–F16 module registry (surface, gate, endpoints)
    models.py           SQLAlchemy tables
    seed.py             synthetic patient, cohort and reset modes
    clock.py            demo-time clock for writes and overdue logic
    schemas.py          draft schemas and feature registry
    prompts/            versioned prompt files per feature
    services/
      context.py        whitelisted context slices and evidence guard support
      llm.py            GPT-4o gateway, validation, call logging
      cached.py         deterministic cached drafts
      rules.py          R1–R6 safety rules
      drafts.py         draft lifecycle and approval side effects
      revenue.py        reconciliation, claim prep, leakage
      ocr.py            seeded scan, PDF text layer, OCR and confidence handling
      timeline.py       event store and current-state projection
  contract_check.py     offline F1–F16 contract check
frontend/
  src/
    components/         shell, evidence drawer, draft reviewer
    pages/              eight workspaces
```

## API snapshot

- `GET /api/meta` — patient, encounter, demo clock, LLM mode
- `GET /api/modules` — canonical F1–F16 registry with workspace, human gate and endpoints
- `GET /api/patients/pat_ravi/state` — current-state projection
- `GET /api/patients/pat_ravi/timeline` — append-only events
- `GET/POST /api/patients/{id}/consents` — F1 consent
- `POST /api/notes/transcribe` — consent-gated MediBytes multipart upload
- `GET /api/notes/transcriptions?encounter_id=...` — local job list for the selected consultation
- `GET /api/notes/transcriptions/{audio_id}?encounter_id=...` — polls MediBytes, saves the transcript and note, and returns the draft
- `POST /api/notes/generate` — F1–F4 drafts
- `POST /api/drafts/{id}/approve|reject|accept-tasks|verify-allergy` — human writes
- `GET/POST /api/alerts...` — F5 queue, evaluate, dismiss with reason
- `GET/POST/PATCH /api/tasks...` — F15 work queue, assignment, acknowledgement, escalation sweep
- `GET/POST /api/documents...` — F8 upload, confirm-field, commit, image/PDF
- `POST /api/icu/flow-sheet/generate` — F7
- `POST /api/investigation-requests/generate` — F10
- `POST /api/referrals/generate` — F11
- `POST /api/discharge/generate` — F9
- `GET /api/revenue/claim-prep`, `POST .../prepare`, `POST .../explain`, `GET .../pack.html` — F12 (Admin only: `revenue_work`, reads included; `GET /api/revenue/leakage` likewise)
- `GET /api/revenue/leakage`, `POST .../explain` — F13
- `GET /api/hospital/dashboard` — F14
- `GET /api/audit` — audit trail; `GET /api/audit/verify` and `GET /api/audit/checkpoint` — Admin-only integrity check and signed checkpoint
- `POST /api/demo/reset?mode=start|rehearsal` — demo control

## Contract check

The module registry is explicit, not inferred from route names. It maps all 16 PRD modules to their workspace, human gate and mounted endpoints:

```powershell
cd backend
.\.venv\Scripts\python contract_check.py
```

The check is offline and prints `CONTRACT CHECK PASSED: 16 modules, N mounted paths`.

## Honesty matrix

### Working for real

- Navigation, all eight workspaces and every module view
- Timeline and current-state projection
- Rule engine (R1–R6)
- Draft generation, evidence guard, edit, reject, approve
- Consent capture and asynchronous MediBytes transcription with status polling
- F2 allergy verification
- F3 proposed tasks, nursing-chart entries and acceptance
- F4 clinician-authored exam/plan editor with human attribution
- Task lifecycle, assignment, acknowledgement and escalation
- OCR confirmation and commit, including PDF text-layer extraction
- Referral and investigation request status transitions
- Claim checklist, contradiction checks, underbilling and leakage comparison
- Review-pack HTML, audit log and LLM call log
- Discharge readiness and signing
- Every model call in live mode

### Seeded or simulated

- Device feeds and vitals
- Patient identity, notes, labs and medication orders
- Cohort patients and their tasks/alerts
- Billing data and amounts
- Insurer/payer transmission (none — export only marks status)
- Value KPIs on the dashboard (illustrative, explicitly labelled)
- Demo transcript text (synthetic, editable in the UI)

## Notes and limitations

- This is a demo, not a medical device. No PHI should be entered.
- There is no authentication; the current user is fixed to Dr. Meera Shah.
- SQLite and synchronous model calls are adequate for a single-user demo, not production.
- Live OCR accepts images and text-layer PDFs. Scanned PDFs without a text layer fall back honestly rather than inventing values.
- The seeded scan is an SVG rendered by the backend, not a real image file.
- Dashboard value KPIs are illustrative and labelled as such.
- Open items before real patient data (decided, not built): the page loads the Inter font from Google Fonts, which tells Google the visitor's address (self-host it with `@fontsource/inter` and tighten the CSP to remove this); encrypted files are read into memory whole, not streamed (the upload cap is 12 MB per file); changing `FILE_ENCRYPTION_KEY` needs the old key kept for reading, there is no re-encrypt command yet; there is no backup, restore drill or off-box storage of audit checkpoints in this repository, so set these up on the database host and rehearse a restore before go-live. `python -m app.migrate_files --orphans` lists encrypted objects no file row points at (read only; run it when the app is quiet and delete by hand only what a second run still lists).
- The demo reset deletes the whole demo data set of the database it runs on. It is refused for a production hospital and needs the demo database login, and it is not meant for a database shared with another hospital.
- External transcription is sent to MediBytes only after the app records consultation-capture consent. Other “send”, “export” and “submit” actions are not executed against external systems.
