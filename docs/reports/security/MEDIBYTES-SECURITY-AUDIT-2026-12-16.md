# MediBytes security and code audit

Date: 16 Dec 2026 · Repository `medibytesinternational-netizen/simple-demo` · Branch `feat/admin-tabs` · Commit `caf1144` · PR #16
Type: **audit and analysis only.** No source file, configuration, database, branch, commit or PR was changed. Nothing was pushed.

---

## 1. Executive summary

**What this repo does.** A hospital demo app (FastAPI + React) where staff sign in, open a patient, and review AI-drafted clinical notes, orders, discharge reports and billing drafts. Data lives in SQLite (the current Railway deploy) or PostgreSQL 18 (the hardened path built in Phases 1–9). **Load assumed:** one hospital, a few dozen staff at once, one uvicorn worker.

**Verdict.** The sign-in, session, audit, row-level-security and file-encryption work from Phases 1–9 holds up where I tested or read it. **One serious hole sits outside all of it: a file-read bug in the page-serving route that works without signing in.** Fix that first. After it come a role bypass on progress notes, a server that freezes during AI calls, and known-vulnerable libraries that parse uploaded files.

| Severity | Count | IDs |
|---|---|---|
| Critical | 1 | AUD-01 |
| High | 4 | AUD-02 to AUD-05 |
| Medium | 11 | AUD-06 to AUD-16 |
| Low | 8 | AUD-17 to AUD-24 |

**How findings were checked.** I tested AUD-01 against a real server. I ran the dependency scanners myself (pip-audit and npm audit). I read the code for most Critical/High/Medium items myself. Three read-only agents covered routes, concurrency and the frontend; where I did not re-read their finding, it is marked **agent-reported**. **No concurrency finding was reproduced at runtime.**

**Fix order.** 1) AUD-01. 2) AUD-02. 3) AUD-04 (upgrade libraries). 4) AUD-03. 5) AUD-05 decision. Then the Mediums.

---

## 2. Findings table

Status: **C-run** = confirmed by running it · **C-code** = confirmed by reading the code path to the end, not run · **Agent** = reported by an agent, not re-read by me · **Verify** = needs more checking.

| ID | Sev | Title | Location | Status | Needs approval? |
|---|---|---|---|---|---|
| AUD-01 | Critical | Anyone can read files outside the web folder, no sign-in | `backend/app/main.py:210-215` | **C-run** | No |
| AUD-02 | High | A nurse can sign a note into the doctors' progress table | `backend/app/services/drafts.py:617-631, 427-431, 449-450` | C-code | Clinical lead |
| AUD-03 | High | AI and upload calls freeze the whole server | `routes/documents.py:110-137`, `routes/platform.py:195-226`, `services/ocr.py:286-326`, `routes/notes.py:135-166` | C-code | No |
| AUD-04 | High | Known-vulnerable libraries parse uploads and requests | `backend/requirements.txt`, `frontend/package.json` | **C-run** (scanners) | No |
| AUD-05 | High | "Production" can run on SQLite with none of the database protections | `backend/app/config.py:152-186`, `README.md` Railway recipe | C-code | **Yes** |
| AUD-06 | Medium | No browser security headers; scripts allowed in note pages | `netlify.toml`, `backend/app/main.py:113`, `frontend/src/features/f16/EventBody.tsx:39`, `frontend/src/api.ts:181-191` | C-code | No |
| AUD-07 | Medium | Some billing and audit data reaches roles that should not see it | `routes/revenue.py:35,95,121`, `routes/hospital.py:216,246,275,324` | C-code | **Yes** |
| AUD-08 | Medium | A confirmed document can be edited and committed again | `routes/documents.py:215-243` | C-code | No |
| AUD-09 | Medium | Double-click or retry can create duplicate clinical records | `services/drafts.py:415`, `services/medicines.py:195-199,272-326`, `services/tasks.py:213-239`, `routes/referrals.py`, `routes/alerts.py`, `routes/labs.py:49-70`, `services/transcription.py:336-354` | Agent (not reproduced) | No |
| AUD-10 | Medium | Lab alert rules miss "<15" values and mishandle signs | `services/rules.py:164-178`, `routes/common.py:303-318`, `routes/documents.py:67-83` | C-code | **Clinical lead** |
| AUD-11 | Medium | Only the newest 1000 events are used for rules and discharge | `services/timeline.py:292`, `services/approval/f09_discharge.py:79`, `routes/icu.py:68` | C-code (limit); effect Agent | Clinical lead |
| AUD-12 | Medium | Long PDFs are read only to page 10, failures are silent | `services/ocr.py:166-172, 344`, `services/intake.py:214` | C-code | Clinical lead |
| AUD-13 | Medium | A missing `MEDIBYTES_ENV` makes the app start in the weakest mode | `backend/app/config.py:~111, 152-186` | C-code | No |
| AUD-14 | Medium | Uploads are fully read before the size check; bodies have no size limits | `routes/documents.py:119-121`, `routes/common.py`, `routes/platform.py:41-50` | C-code | No |
| AUD-15 | Medium | Errors in print/open flows are swallowed (patient safety) | `frontend/src/pages/DischargeReport.tsx:19-21`, `frontend/src/pages/ReferralForm.tsx:144` | Agent | No |
| AUD-16 | Medium | Real data is sent to outside AI services; no approval record | `services/llm.py`, `services/ocr.py:286-326`, `services/intake.py:176`, config | C-code | **Yes** |
| AUD-17 | Low | Consent can be written to the wrong patient's visit | `routes/meta.py:119-128` | Agent | No |
| AUD-18 | Low | Credit pack purchase can overwrite a concurrent charge | `services/credits.py:108-116` | C-code | No |
| AUD-19 | Low | API docs are public; container runs as root | `backend/app/main.py:44`, `Dockerfile:8-16` | C-code | No |
| AUD-20 | Low | Sign-in throttle is per process, and can lock new devices out | `services/login_limits.py` | C-code (documented shortcut) | **Yes** (policy) |
| AUD-21 | Low | Raw error text reaches the user | `main.py:175-177`, `frontend/src/api.ts:91-104` | C-code | No |
| AUD-22 | Low | Reading the task list writes to the database | `routes/tasks.py:44-45`, `services/tasks.py:294-325` | Agent | No |
| AUD-23 | Low | Remaining database-security and storage gaps from Phase 10 | see section 5 | C-code | **Yes** |
| AUD-24 | Low | Smaller frontend and data-quality items | see section 5 | mixed | No |

---

## 3. Detailed findings

### AUD-01 — Critical — Anyone can read files outside the web folder, no sign-in
**File:** `backend/app/main.py:210-215` (route `/{full_path:path}`).
**What it is.** The catch-all route serves the React app. For any path it builds `FRONTEND_DIST / full_path` and returns it if it is a file. It never checks that the result stays inside `frontend/dist`. The route is not under `/api/`, so the sign-in check (`_needs_actor`, `main.py:134`) does not apply.
**How to trigger.** `curl --path-as-is http://<host>/../../README.md`, or with `%2f` instead of `/`.
**Evidence (I ran it).** On a real uvicorn server I started on a spare port with lifespan off, so no database was touched: both forms returned status 200 and the 34,113-byte repo README, which lives outside `frontend/dist`. A normal `/README.md` returned the 1,222-byte `index.html`. A direct call to the app showed the same. I then stopped my server. I did **not** try to read any secret or database file.
**Impact.** Unauthenticated read of any file the server process can read. On the Railway layout (`Dockerfile`: app in `/app`, SQLite at `/data/medibytes.db` per the README), `/../../../data/medibytes.db` points at the whole database. That is by path reasoning; I did not test the Railway layout. The container runs as root (AUD-19), so the reachable set is large. `.dockerignore` keeps `backend/.env` and the local `.db` out of the image, which helps for `.env` but not for `/data`. Whether `/proc/self/environ` (secrets) is readable this way needs checking, since proc files report size 0.
**Fix.** Resolve the path and refuse anything outside the folder:
`candidate = (FRONTEND_DIST / full_path).resolve(); if candidate.is_relative_to(FRONTEND_DIST.resolve()) and candidate.is_file(): ...`
Add one test: `/../../README.md` must return the index page, not the README.
**If skipped.** Total data exposure on any internet-facing deployment, and nothing would show in the audit trail.
**Test gap.** No test touches this route (grep of `backend/tests`: none).
**Status:** **Confirmed by running it.**

### AUD-02 — High — A nurse can sign a note into the doctors' progress table
**File:** `backend/app/services/drafts.py:617-631` (`may_act_on_draft`), `:427-431`, `:449-450` (`approve_draft`); route `routes/drafts.py:125-139`.
**What it is.** The approve route asks `may_act_on_draft` whether the user may approve, using the role stored on the **saved** draft. A nurse may approve a nurse-table draft. `approve_draft` then replaces the draft's content with the content sent in the request body, and picks the table from the **new** `role`. `role` is a field the request may set (`schemas.py:174`, `"doctor" | "nurse"`).
**How to trigger.** A nurse sends `POST /api/drafts/{nurse F4 draft}/approve` with `content.role = "doctor"`. The permission check passes on the old role. The event is written as a doctor-table progress note, signed by the nurse. Doctor-table rows are meant to need Senior approval.
**Impact.** A clinical sign-off rule is bypassed; the doctors' table can hold unreviewed nurse-signed entries. Other code that reads the doctor table (such as raising investigation requests from a note) then treats it as doctor-approved.
**Fix.** In `approve_draft`, re-run the permission check against the role in the final content, or reject a body whose `role` differs from the stored draft's role.
**Status:** Confirmed by reading the full path; **not run**. A short test should be written first.

### AUD-03 — High — AI and upload calls freeze the whole server
**Files:** `routes/documents.py:110-137` (`async def document_upload`), `routes/platform.py:195-226` (`async def intake_document`), `services/ocr.py:286-326` (OpenAI call, `timeout=60`), `services/intake.py:176-201`, `routes/notes.py:135-166` (`async def` polls that call the AI to build a draft).
**What it is.** These handlers are `async def` but call the synchronous database and the synchronous OpenAI client directly. That blocks the event loop, so every other request waits. The app runs one worker. `credits.charge` also takes a row lock before the AI call and keeps it until the commit, so other charges wait too.
**How to trigger.** Live AI mode (an API key set and `LLM_MODE` not `cached`). Upload one scan; the server answers nothing else, including `/api/health`, until the call returns (up to 60 s per call).
**Impact.** One slow upload stalls every user. Railway's health check could mark the service unhealthy and restart it.
**Fix.** Make these routes plain `def` (FastAPI then runs them in its thread pool), as the other routes already are. Keep `await` only for the actual async httpx call to the transcription service.
**Status:** Confirmed by reading; **not load-tested.** Also noted by an agent for `notes.py`.

### AUD-04 — High — Known-vulnerable libraries parse uploads and requests
**Files:** `backend/requirements.txt`, `frontend/package.json`.
**Method:** `pip-audit` on `requirements.txt` (46 packages) and `npm audit --omit=dev`, run today.

| Package | Pinned | Advisories | First version with all fixes | Why it matters |
|---|---|---|---|---|
| pypdf | 5.1.0 | 67 | 6.21.4 | Parses every uploaded PDF (`ocr.py:170`, `intake.py`) |
| starlette (via fastapi 0.115.6) | 0.41.3 | 7 | 1.3.1 | Request handling, sessions, static files |
| python-multipart | 0.0.20 | 6 | 0.0.31 | Parses every file upload |
| python-dotenv | 1.0.1 | 1 | 1.2.2 | Reads `.env` |
| react-router-dom | 6.30.6 | 2 (1 high) | 7.18.7 (major) | Open redirect and a ReDoS in the router |

I did **not** check which advisories are actually reachable from this app. Several pypdf advisories are about malformed PDFs causing hangs or high memory, which fits an upload feature, but I have not tested any.
**Fix.** Upgrade pypdf and python-multipart first (they touch attacker-supplied files), then fastapi/starlette together. Run the full suite after each. react-router 7 is a major upgrade; check whether the app uses `redirect()` or `<Link to>` with data from users before deciding.
**Status:** Confirmed by the scanners. Exploitability per advisory: needs verification.

### AUD-05 — High — "Production" can run on SQLite with none of the database protections
**Files:** `backend/app/config.py:152-186` (`startup_problems`), `README.md` Railway section, `Dockerfile`.
**What it is.** The documented Railway setup sets `MEDIBYTES_ENV=production` with `DATABASE_URL=sqlite:///...`. Start-up does not refuse that. On SQLite there is no row-level security, no separate login, no no-DELETE login, and the audit triggers can be dropped by anyone who can open the file. The application checks (sign-in, sessions, roles, CSRF) still apply.
**Impact.** A deployment labelled "production" has none of the Phase 4–5 database defences. Together with AUD-01 the whole file is readable.
**Fix / decision.** Either refuse SQLite when `MEDIBYTES_ENV=production`, or document the current Railway service as a synthetic-data demo. This is Phase 10 decision D2.
**Status:** Confirmed. **Needs team lead approval.**

### AUD-06 — Medium — No browser security headers; scripts allowed in note pages
**Files:** `netlify.toml` (no `[[headers]]`), `backend/app/main.py:113` (only `X-Content-Type-Options` is set), `frontend/src/features/f16/EventBody.tsx:39`, `frontend/src/api.ts:181-191`.
- No Content-Security-Policy, `X-Frame-Options`/`frame-ancestors`, `Referrer-Policy`, HSTS or `Permissions-Policy` (the app records the microphone), on either the FastAPI-served app or Netlify. The app can be framed (clickjacking).
- The note viewer iframe uses `sandbox="allow-modals allow-same-origin allow-scripts"` on a blob of server-made HTML. That pair of flags lets any script in the page run with full access to the app. The new-tab opener (`window.open("", "_blank")`) has no `noopener`.
- **Not exploitable today as far as I read:** the generated note builders escape their values (`note_document.py` uses `html.escape`), and uploads cannot be HTML or SVG (allowlist, Phase 1). The risk is a future missed escape. The generated page also has an inline `onclick="window.print()"`, so a strict CSP would need that changed.
**Fix.** Add the headers in one place (FastAPI middleware and Netlify). Drop `allow-scripts` and `allow-same-origin` from the iframe, or replace the inline `onclick`.
**Status:** Confirmed (config and code read); no exploit found.

### AUD-07 — Medium — Some billing and audit data reaches roles that should not see it
**Files:** `routes/revenue.py:35,95,121` (three GET routes with no `require`), `routes/hospital.py:216,246,275,324` (`recent_audit` in the dashboard).
- `GET /revenue/claim-prep`, `/revenue/claim-prep/pack.html` and `/revenue/leakage` have no role check. The permission table gives `revenue_work` to Admin only, so Nurse and Junior can read billing totals and unbilled items.
- The dashboard needs only `view_dashboard` (Admin and Senior), but returns the recent audit entries, which the table limits to `view_audit` (Admin). Edited-draft entries hold the before/after note text across patients.
- Smaller: `/alerts/quality`, `/integrations/status`, `/credits`, `/users` have no role gate.
**Fix.** Decide the intended audience, then add `require(...)` or remove the field for Senior. I did not decide this: the permission table is yours.
**Status:** Route definitions confirmed by reading; responses not exercised. **Needs team lead approval** (permission design).

### AUD-08 — Medium — A confirmed document can be edited and committed again
**File:** `routes/documents.py:215-243` (`confirm-field`).
The sibling route `/fields` (line 250) refuses a document whose `ocr_status` is `confirmed`; `confirm-field` has no such check. A doctor can change a value after the document is already on the timeline. If every field is then confident, the status goes back to `reviewed` and `/commit` can run again, writing altered or duplicate lab events. Same rule applied in two places, differently.
**Fix.** Add the same 409 guard. One test.
**Status:** Confirmed by reading.

### AUD-09 — Medium — Double-click or retry can create duplicate clinical records
**Files (agent-reported lines):** `services/drafts.py:415` (approve checks status in memory, no lock, no unique key), `services/medicines.py:195-199, 272-326` (two active orders; two "given" doses), `services/tasks.py:213-239`, `routes/referrals.py:78-143`, `routes/alerts.py:110-153`, `routes/labs.py:49-70`, `services/transcription.py:336-354` (two overlapping status polls can create two transcripts and two charges), `integrations/ingest.py:86-103`.
**What it is.** Many state changes read the current status, then write, without a lock or unique constraint. Two requests at the same moment both pass. A sequential retry of approve is safe (it returns the existing event, `drafts.py:415`).
**Impact.** Duplicate medication administration records and duplicate orders, discharge events or referrals. For doses, this is patient-safety relevant.
**Fix.** For each, an atomic conditional update (`UPDATE ... WHERE status = 'x'`) or a unique key, starting with administrations and approvals.
**Status:** **Agent-reported; I did not reproduce any of these.** Needs a concurrency test per path.

### AUD-10 — Medium — Lab alert rules miss "<15" values and mishandle signs
**Files:** `services/rules.py:164-178`, `routes/common.py:303-318`, `routes/documents.py:67-83`.
- Rule R1 (metformin with eGFR under 30) does `float(value)`. A reported "<15" raises `ValueError` and is treated as no value, so **the alert never fires for the most severe results.** The lookup also needs the lab name to be exactly `egfr`.
- `_document_to_labs` (`common.py`) takes the first two numbers of the reference range and ignores signs: "-2 to 2" becomes 2 to 2, so a value of 0 is flagged low; "nan" passes `float()` and is flagged normal. `_lab_flag` in `documents.py` handles `>` and `<` ranges; `_document_to_labs` does not. Two implementations of one rule that disagree.
**Fix.** One shared flag function that handles `<`/`>` values and signed ranges. Do **not** change thresholds or rules without the clinical lead.
**Status:** Confirmed by reading. **Needs clinical lead approval.**

### AUD-11 — Medium — Only the newest 1000 events are used for rules and discharge
**Files:** `services/timeline.py:292`, `services/approval/f09_discharge.py:79`, `routes/icu.py:68, 146`, also `claims.py:58`, `context.py:176`, `leakage.py:159`, `routes/hospital.py:255`.
`list_events(..., limit=1000)` returns the newest 1000. A long ICU stay with one device reading a minute passes 1000 events in about 17 hours, pushing admission orders and home medicines out of the window. Rules, discharge readiness and the flow sheet then see wrong or missing data.
**Fix.** Query the event types each rule needs, not the newest N of everything.
**Status:** The limit is confirmed by grep. The wrong-result effect is **agent-reported**, not reproduced. **Needs clinical lead.**

### AUD-12 — Medium — Long PDFs are read only to page 10, failures are silent
**File:** `services/ocr.py:166-172` (`reader.pages[:10]`, `except Exception: return []`), `:344`, `services/intake.py:214`.
A 12-page lab PDF with results on pages 11–12 yields no fields, with no warning. A failed or hung live-AI read is swallowed with no log or audit entry (agent-reported for `ocr.py:344`, `intake.py:214`).
**Fix.** Read all pages up to a stated cap and warn when truncated; log and surface read failures.
**Status:** Confirmed for the page cap and the swallow. **Needs clinical lead** on the cap.

### AUD-13 — Medium — A missing `MEDIBYTES_ENV` makes the app start in the weakest mode
**File:** `backend/app/config.py` (`medibytes_env` default `""`), `startup_problems` (checks run only when it is `production`).
If the variable is forgotten on a real deployment: the session cookie is not marked Secure, secrets may be unset (a random session key per start), and the demo reset (deletes patient data and the audit trail) is allowed. The safe behaviour depends on someone setting one variable.
**Fix.** Default to the strict mode, or refuse to start when a non-local database URL is used without an explicit environment.
**Status:** Confirmed by reading.

### AUD-14 — Medium — Uploads are fully read before the size check; bodies have no size limits
**Files:** `routes/documents.py:119-121` (`await file.read()` then a 12 MB check), `routes/common.py` (`transcript`, `title`, `content: dict`), `routes/platform.py:41-50` (`phone`, `allergies`, `intake_ids` unbounded), `routes/icu.py` (`ReadingRequest`).
The intake and audio routes read at most the limit plus one byte; this route reads everything first. There is no body-size limit in the app or Uvicorn. A signed-in user with upload rights can send a very large file; it is held in memory. Many request fields have no `max_length`.
**Fix.** Use the same bounded read as the other routes; add a size limit in front; set `max_length` on stored text fields.
**Status:** Confirmed by reading. Requires a signed-in user with the right role.

### AUD-15 — Medium — Errors in print and open flows are swallowed (patient safety)
**Files (agent-reported):** `frontend/src/pages/DischargeReport.tsx:19-21`, `ReferralForm.tsx:144`: `openStoredFile(...).catch(() => undefined)` after a successful generate. If the tab is blocked or the fetch fails, the user sees nothing and may think the document was not made, or never see it.
**Fix.** Show the error like the other call sites.
**Status:** Agent-reported.

### AUD-16 — Medium — Real data is sent to outside AI services
**Files:** `services/llm.py`, `services/ocr.py:286-326`, `services/intake.py:176-201`, `integrations/medibytes_transcription.py`.
In live mode patient text, scans and audio go to OpenAI or Hugging Face, and audio to the MediBytes transcription service (the base URL defaults to a Railway host). That is by design. The repo records no data-processing agreement, region or consent decision.
**Decision needed.** Whether real patient data may be sent to these services at all, and under what agreement. Until then keep `LLM_MODE=cached` for any real data.
**Status:** Confirmed by reading. **Needs team lead approval.**

### AUD-17 — Low — Consent can be written to the wrong patient's visit
**File (agent-reported):** `routes/meta.py:119-128`. The patient comes from the URL path; the default visit comes from `X-Patient-Id`. A doctor with another patient open can post `/patients/A/consents` without a visit id and get a consent event for patient A on patient B's visit.
**Fix.** Resolve the visit from the path patient. **Status:** Agent-reported.

### AUD-18 — Low — Credit pack purchase can overwrite a concurrent charge
**File:** `services/credits.py:108-116` (`account.balance += size` read-modify-write). The charge itself is atomic (Phase 6), but a concurrent pack purchase can set the balance from a stale read and wipe a charge. Admin-only action, rare. **Fix:** `UPDATE ... SET balance = balance + :size`. **Status:** Confirmed by reading.

### AUD-19 — Low — API docs are public; container runs as root
`backend/app/main.py:44`: `/docs` and `/openapi.json` are served without sign-in (FastAPI defaults; the sign-in check covers only `/api/`). `Dockerfile:8-16` has no `USER` line. The second makes AUD-01 worse. **Fix:** turn off the docs in production; add a non-root user. **Status:** Confirmed.

### AUD-20 — Low — Sign-in throttle is per process, and can lock new devices out
`services/login_limits.py`. By design (a marked `shortcut:`): counts live in memory, fine for one worker. Side effects: after 5 failures anyone can lock every browser that has no device cookie for that account for up to 15 minutes; flooding 10,000 junk names evicts the lock entry (a rate-limit bypass at about 2,000 junk attempts per real one). Not a defect at one worker; the policy is pending approval. **Status:** Confirmed by reading. **Needs team lead approval** (policy).

### AUD-21 — Low — Raw error text reaches the user
`main.py:175-177` returns `str(exc)` for every `ValueError` as a 400 (this also catches parsing bugs). The frontend shows `detail` text in about 40 places (`api.ts:91-104`). Information disclosure only; React escapes it. **Fix:** map known errors to fixed messages. **Status:** Confirmed.

### AUD-22 — Low — Reading the task list writes to the database
**Files (agent-reported):** `routes/tasks.py:44-45` runs `run_escalations` and commits on a `GET`; the 60-second background job does the same. Concurrent reads can write duplicate escalation audit rows; with more than one worker the job runs in each. **Fix:** leave escalation to the job. **Status:** Agent-reported.

### AUD-23 — Low — Remaining gaps already listed in Phase 10
Not re-tested here: `seed.py` demo-reset deletes are not tenant-scoped (`seed.py:~55-57, 691, 786`; they run only on a login that can DELETE, which production does not have); orphaned encrypted file objects have no sweep; no file re-encryption on key rotation; files are held in memory, not streamed (12 MB / 25 MB caps); `leakage._tariff` commits pending work (`services/leakage.py:79-82`, agent-reported); no backups, restore drill or checkpoint storage.

### AUD-24 — Low — Smaller frontend and data-quality items
- `frontend/index.html:8-10`: fonts load from Google on every page view (users' addresses go to Google; no SRI).
- `frontend/src/api.ts:138-145, 13, 47`: sign-out does not clear the stored `mb_patient`, so the next person on that browser sends the old patient id until they pick another (the server still checks that the patient exists).
- `netlify.toml:13`: `VITE_DEMO_MODE = "true"` for every Netlify build, which skips sign-in in the browser. It reaches no backend; the risk is forgetting to turn it off once a backend is connected.
- `ReadingRequest` and some fields take any text length (see AUD-14).
- `GET /patients` and `/hospital/patients` list every patient to any signed-in role (the accepted Phase 3 limit: `X-Patient-Id` is chosen by the browser, no care-team confidentiality).

---

## 4. Already fixed, false positives, duplicates

### Already fixed (with evidence)
Evidence is the test file or the code I read; "tests pass" means the Phase 9 regression: SQLite 1292, PG18 1293, clinical 434, restricted login 434, 0 failures.

| Earlier problem | Evidence it is fixed |
|---|---|
| Default user, forged identity header | `main.py:81-107` fail-closed; `X-User-Id` only in test mode and refused elsewhere (`config.py` `startup_problems`); `test_phase1_security.py` |
| CSRF on a cookie session | `main.py:93,127-128` custom header on every write plus `SameSite=strict`; frontend sends it on every call (agent read `api.ts`) |
| Uploaded HTML/SVG served as a page | `services/uploads.py` allowlist by content; `main.py:113` `nosniff`; `documents.py:198-206` |
| Shared sign-in, weak sessions | Argon2id, server-side `user_sessions`, revocation (`services/auth.py`); `test_phase2_auth.py` |
| System link secret | constant-time compare (`identity.py:255-260`), checked in the dependency too (`:277-283`) |
| Cross-hospital reads | forced RLS and explicit tenant filters; `test_phase4_rls.py`, `test_phase9_repositories.py` as superuser and restricted login |
| Audit edits | triggers and hash chain; `test_phase5_audit.py` |
| Credit race and long lock | atomic spend, F9 reordered; `test_phase6_perf.py` |
| File bytes in the DB, hex reads | encrypted object storage; `test_phase7_storage.py` |
| Demo reset on a real hospital | `hospital.py:395-413` refuses production and refuses a login without DELETE |
| Unscoped intake/transcription deletes | now tenant-scoped (`repositories/intake_captures.py:60-70`) |
| SQL injection | grep of `backend/app`: no user input reaches SQL text. `db.py:241,245` build SQL from a fixed table list; `db_roles.py` uses `sql.Identifier`; the one f-string in `intake_captures.py` embeds a constant subquery |
| Committed secrets | pattern scan of all tracked files: none found; no `.env` or `.db` is tracked; `.dockerignore` excludes `.env` and the local DB |

### False positives and non-issues
- **CORS with credentials:** the allow-list is four fixed localhost origins, not a wildcard (`main.py:45-56`). No issue.
- **Frontend XSS:** no `dangerouslySetInnerHTML`, `innerHTML`, `eval` or `document.write`, and no `console.*` of patient data (grep by agent). The note HTML escapes its values (OPD builder read by me). Only the defence-in-depth gap in AUD-06 remains.
- **Role read from localStorage:** `mb_user` is used only in demo mode; the real role comes from the server's `/auth/me` (agent read `roles.ts`).
- **Body fields `actor`, `editor`, `approved_by`:** accepted but **never used** to record who acted; every write uses the signed-in user (agent grep, plus `drafts.py:129` comment and code).
- **Repeated approve:** a sequential second approve returns the existing event (`drafts.py:415-417`). Only the simultaneous case is open (AUD-09).
- **Password timing and user enumeration:** a dummy hash is checked for unknown names and one answer is used for every failure (`services/auth.py:77-85`, `routes/auth.py:16-19`).

### Duplicates and merged findings
- AUD-03's blocking AI call appears twice in the agent reports (the upload route and the intake route): merged.
- FE-01, FE-02 and FE-08 from the frontend review are one finding (AUD-06).
- The lab-flag logic exists twice (`common.py` and `documents.py`) and disagrees: counted once (AUD-10).
- Phase 10's R1 (SQLite in production) and the config guard are one finding (AUD-05); R6 is in AUD-23.

---

## 5. Missing security controls
1. A path check on file serving (AUD-01).
2. Browser security headers and a CSP (AUD-06).
3. A request body size limit (AUD-14).
4. Concurrency protection (locks or unique keys) on clinical state changes (AUD-09).
5. A role check on three revenue reads and on audit content in the dashboard (AUD-07).
6. An automated dependency vulnerability check in CI. Today nothing runs pip-audit or npm audit.
7. A refusal of SQLite or an unset environment in production (AUD-05, AUD-13).
8. Off-box audit checkpoints, backups and restore tests (Phase 10, still open).
9. Care-team confidentiality for patient access (the accepted Phase 3 limit).

## 6. Test coverage gaps (named, not fixed)
- No test for the page-serving route or path traversal (AUD-01).
- No test that a nurse cannot move a draft to the doctors' table (AUD-02).
- No concurrency test for approve, give-medicine or task transitions (AUD-09).
- No test for lab values like "<15" or negative reference ranges (AUD-10).
- No test that the revenue reads refuse Nurse and Junior (AUD-07).
- No test for events beyond the 1000 window (AUD-11) or PDFs over 10 pages (AUD-12).
- The tests added in Phases 1–9 cover the earlier fixes (see section 4); those areas are not repeated here.

## 7. Prioritised recommendations
**Do first (one sitting each, no design decision needed)**
1. AUD-01: path check plus one test.
2. AUD-04: upgrade pypdf and python-multipart, then fastapi/starlette; re-run the suite after each.
3. AUD-02: re-check the role in `approve_draft`; test first.
4. AUD-03: change the five `async def` routes to `def`.
5. AUD-08, AUD-13, AUD-14, AUD-19: small guards.

**Needs a team lead decision before any change**
AUD-05 (SQLite in production), AUD-07 (who may see billing and audit data), AUD-16 (outside AI services and real data), AUD-20 (sign-in lockout policy), AUD-23 (Phase 10 decisions).

**Needs the clinical lead**
AUD-10 (lab rules), AUD-11 (event window), AUD-12 (PDF page cap), AUD-02 (progress note signing rule).

**Then**
AUD-09 with concurrency tests; AUD-06 headers; AUD-15 and AUD-17 to AUD-24.

## 8. What was and was not covered
**Read or run by me:** `main.py`, `config.py`, `db.py` (tenant session, write tracking), `services/auth.py`, `login_limits.py`, `routes/auth.py`, `routes/documents.py`, `routes/platform.py`, `routes/integration.py`, `services/identity.py` (permissions, context, system secret), `routes/common.py`, `services/note_document.py`, parts of `services/drafts.py`, `ocr.py`, `intake.py`, `file_store.py`, `rules.py`, `credits.py`, `hospital.py` (reset), the transcription client, Dockerfile, `.dockerignore`, `netlify.toml`; the AUD-01 test; pip-audit and npm audit; a secret-pattern scan of all tracked files.
**Covered by agents only:** the route-by-route role and patient binding table (about 117 routes), the concurrency and error-handling review of the services, and the frontend sweep. Their line numbers were not all re-read.
**Not read or not checked:** `services/insights.py`, `claims.py`, `reconciliation.py`, `progress.py`, `context.py` internals; `integrations/ingest.py` and `fhir.py`; most approval validators other than F4; the PostgreSQL migrations beyond Phases 4–7; `frontend/src/demo/fixtures.json` (about 5,700 lines, not checked for real patient data); the Railway deployment itself; GitHub Actions on `caf1144`; any load or concurrency testing; whether each dependency advisory is reachable.

## 9. Confirmation of audit rules
No source file, configuration or database was modified. No commit, push, branch or PR was made. The one server I started (port 8765, lifespan off, no database) was stopped; I did not touch the app on port 8000 or any existing database. `pip-audit` was installed into my scratch virtualenv outside the repo. Nothing was fixed; nothing is claimed as fixed beyond the evidence in section 4. `git status` shows a clean working tree at `caf1144`.
