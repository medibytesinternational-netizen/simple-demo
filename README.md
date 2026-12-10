# MediBytes ARD — working demo

A runnable demo of the MediBytes ARD concept: a GPT-4o drafting layer over a seeded patient timeline, deterministic safety rules, evidence-linked drafts, human-only writes, and a complete audit trail.

Synthetic data only. Not for clinical use. No claim is submitted and nothing is sent to a payer, laboratory, specialist or external system.

## Stack

- **Backend** — Python 3.13, FastAPI, SQLAlchemy, SQLite
- **Frontend** — React 18, Vite, TypeScript, React Query
- **Model** — OpenAI `gpt-4o` or Hugging Face Inference Providers, with a deterministic cached mode when no model key is present
- **Transcription** — MediBytes Transcription API, consent-gated and asynchronous

Most screens work without external credentials using deterministic cached drafts. Voice capture needs the MediBytes audio job API (`MEDIBYTES_BASE_URL`); it returns a raw transcript, which this app turns into each screen's draft with its existing LLM layer or cached rules.

## Quick start

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env    # add OPENAI_API_KEY and MediBytes server-side credentials as needed
.\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Sign-in (SEC-01): every API request needs a session. For local development set `MEDIBYTES_ENV=development` in `backend/.env`; with `MEDIBYTES_DEMO=1` as well, the sign-in page offers the four demo staff. Otherwise create accounts with the operator CLI (passwords are typed at a hidden prompt):

```powershell
.\.venv\Scripts\python -m app.scripts.users add <username> "<display name>" <doctor|senior_doctor|junior_doctor|nurse>
.\.venv\Scripts\python -m app.scripts.users set-password|disable|enable <username>
.\.venv\Scripts\python -m app.scripts.users list
```

### 2. Frontend

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**. Frontend tests: `npm test` (Vitest, no browser needed).

### Production-style single server

```powershell
cd frontend
npm run build
cd ..\backend
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open **http://127.0.0.1:8000**. FastAPI serves the built React app. Changes are refused (403) from an origin that is not allowed, so first set `MEDIBYTES_ALLOWED_ORIGINS=http://127.0.0.1:8000` in `backend/.env` (SEC-08).

### Deploy on Railway

The root `Dockerfile` builds the React app and serves it from FastAPI as one service; `railway.json` sets the health check (`/api/health`). Create a Railway service from this repo, mount a volume at `/data`, and set:

```env
DATABASE_URL=sqlite:////data/medibytes.db
UPLOADS_DIR=/data/uploads
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o
LLM_MODE=auto
MEDIBYTES_BASE_URL=https://product-production-b091.up.railway.app
MEDIBYTES_TIMEOUT_SECONDS=120
MEDIBYTES_ALLOWED_ORIGINS=https://<the exact address users open>
```

Before deploying (SEC-08):
- Set `MEDIBYTES_ALLOWED_ORIGINS` to the exact origin users open the app on (scheme, host and any non-default port; a custom domain needs its own entry). Unset, the deployment allows only the local development origins and every change made in the browser is refused with 403.
- The hospital-system operator must add `X-MediBytes-Client: web` to every request it sends (`POST /api/ingest/fhir`, `POST /api/integrations/outbox/retry`), as well as `X-System-Id` and `X-System-Key`.

Keep it at one replica (SQLite). Leave `VITE_DEMO_MODE` unset; it is only for the Netlify preview.

## Live GPT-4o and MediBytes transcription

Copy `backend/.env.example` to `backend/.env` and set:

```env
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o
LLM_MODE=auto
MEDIBYTES_BASE_URL=https://product-production-b091.up.railway.app
MEDIBYTES_TIMEOUT_SECONDS=120
```

`LLM_MODE=auto` uses live GPT-4o when a key is present, otherwise cached drafts. Set `LLM_MODE=cached` to force deterministic drafts even with a key. Audio transcription uses the MediBytes audio job API at `MEDIBYTES_BASE_URL`. The backend uploads one file to `POST /api/audio/jobs`, then polls `GET /api/audio/jobs/{job_id}` until the job is `completed` and reads the raw `transcript`. The service has no API key and no callback, so there is nothing to configure beyond the URL, and nothing is pushed to the app. The server-assigned `job_id` is stored against the app's own `audio_id`.

MediBytes job states map onto the app's four: `receiving` and `queued` show as queued; `validating`, `diagnosing`, `routing` and `transcribing` show as running; `completed` is succeeded; `failed`, `cancelled` and `discarded` (almost no speech found) are failed, with a plain-language reason from the job's `error_code`.

Limits enforced by MediBytes, and checked here before the upload where possible: `.wav .flac .mp3 .m4a .ogg .webm` only (`.mp4` and `.aac` are refused), at most 25 MB, and between 0.25 seconds and 2 minutes of audio. Longer consultations come back as "longer than 2 minutes" and must be recorded in parts. The 2-minute limit cannot be checked locally, so it is reported after the upload.

MediBytes returns plain text only, so the app sorts the transcript into the six sections the hospital-format screens are built from (`present_illness`, `examination_findings`, `previous_diagnosis`, `plan_of_management`, `diet_instructions`, `general_instructions`), once per recording, in `services/note_structure.py`. The sections hold only the speaker's own sentences and a section that was not spoken stays empty. With a language-model key the model sorts the sentences, and its answer is rejected (and the cue-word sorter used instead) if it adds a word that was not spoken or leaves out a sentence; without a key, or on any failure, fixed cue words decide. Cue-word sorting is a demo-level shortcut and can misfile a sentence that mixes topics. Negations, doses and similar phrases are listed in `needs_review` for the clinician to check first.

The raw transcript, the sorted note and `needs_review` are stored with the job and the encounter's transcript event, and each screen's report is built from the note with the same template step as before (live LLM, or cached rules without a key). Fields the note cannot support, such as an admission ward or a referral unit chief, stay empty for clinician completion. OPD, admission, ward-round, progress-note, referral and intake audio share the same backend client. Speech recognition can mishear words that reverse meaning, such as "denies" or drug names, so every draft stays unapproved until a clinician reviews it. For new-patient intake, details the patient states aloud (name, age, allergies) pre-fill the registration form, and the OPD draft is created once the patient is registered.

The MediBytes audio job API has no authentication: anyone with its address can upload audio, and anyone with a `job_id` can read that job's transcript. Do not send real patient audio to it until it is protected.

Clinical timestamps use the hospital timezone (`Asia/Kolkata`). API timestamps without an offset are treated as hospital wall-clock times; timestamps with an offset are normalized to that timezone before storage and display. Date-only values stay dates and are not shifted through UTC.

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

Every `POST`/`PUT`/`PATCH`/`DELETE` needs the header `X-MediBytes-Client: web` and, if the caller sends an `Origin`, an allowed origin (`MEDIBYTES_ALLOWED_ORIGINS`); otherwise 403 (SEC-08). The frontend sends the header on every request.

Every `/api` request except `/api/health`, `/api/auth/*` and the hospital link's `/api/ingest/*` (system key, SEC-04) needs a signed-in session cookie, otherwise 401 (SEC-01). `X-User-Id` is ignored. Sessions end after 8 hours or 30 idle minutes. Five failed sign-ins for one username from one address pause that pair for up to 15 minutes, and one address is capped at 50 failures (429, SEC-13). A username that signed in successfully from that address in the last 7 days is exempt from the address cap (its own five-try limit still applies), so one bad actor on a shared hospital network cannot lock out every staff member (G3). Behind a proxy, set `FORWARDED_ALLOW_IPS` (see `backend/.env.example`) so these limits see real client addresses.

The interactive API docs (`/docs`, `/redoc`, `/openapi.json`) are served only when `MEDIBYTES_API_DOCS=1` (SEC-16). Request bodies over 26 MB are refused with 413 (SEC-12).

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
- `GET /api/revenue/claim-prep`, `POST .../prepare`, `POST .../explain`, `GET .../pack.html` — F12
- `GET /api/revenue/leakage`, `POST .../explain` — F13
- `GET /api/hospital/dashboard` — F14
- `GET /api/audit` — audit trail
- `POST /api/demo/reset?mode=start|rehearsal` — demo control; only when `MEDIBYTES_DEMO=1`, with the JSON body `{"confirm": "RESET"}`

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
- External transcription is sent to MediBytes only after the app records consultation-capture consent. Other “send”, “export” and “submit” actions are not executed against external systems.
