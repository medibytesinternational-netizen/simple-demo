# MediBytes – Authorization Rules

| | |
|---|---|
| Version | 1.1, 31 December 2026 (decisions of 31 December recorded, Section 6) |
| Covers | ASVS 5.0.0 V8.1.1–V8.1.4 (and the controls behind V8.2.2–V8.2.4, V8.3.3, V8.4.2) |
| Source of truth | The code. The role × action table below is checked against `PERMISSIONS` by `backend/tests/test_authorization_rules_doc.py`; a change to one without the other fails the tests. |
| Status of values | Every value marked **PROVISIONAL** waits on the named owner. Values marked **decided** were communicated on 31 December 2026 and still need a signature (Section 6). |

## 1. Who may do what (function level)

The server decides every action with `identity.require(action)` (`backend/app/services/identity.py`). A refusal is a 403 and an `access_denied` security event. The browser only hides buttons using the same table (from `/api/meta`); it never decides.

"Admin" is the role id `doctor`. "System link" is the hospital system integration (`sys_hms`), not a person.

| Action | Admin | Senior doctor | Junior doctor | Nurse | System link |
|---|---|---|---|---|---|
| `register_patient` | Yes | — | — | — | — |
| `revenue_work` | Yes | — | — | — | — |
| `buy_credits` | Yes | — | — | — | — |
| `view_audit` | Yes | — | — | — | — |
| `reset_workspace` | Yes | — | — | — | — |
| `manage_accounts` | Yes | — | — | — | — |
| `review_care_team` | Yes | — | — | — | — |
| `view_dashboard` | Yes | Yes | — | — | — |
| `view_insights` | Yes | — | — | — | — |
| `progress_report` | — | Yes | Yes | Yes | — |
| `consent` | — | Yes | Yes | — | — |
| `clinical_draft` | — | Yes | Yes | — | — |
| `edit_draft` | — | Yes | Yes | — | — |
| `approve_draft` | — | Yes | — | — | — |
| `reject_draft` | — | Yes | — | — | — |
| `discharge_draft` | — | Yes | Yes | — | — |
| `sign_discharge` | — | Yes | — | — | — |
| `discharge_report` | — | Yes | Yes | — | — |
| `verify_allergy` | — | Yes | Yes | — | — |
| `acknowledge_alert` | — | Yes | Yes | Yes | — |
| `acknowledge_critical_alert` | — | Yes | — | — | — |
| `dismiss_alert` | — | Yes | — | — | — |
| `run_rules` | — | — | — | — | Yes |
| `order_medicine` | — | Yes | — | — | — |
| `give_medicine` | — | — | — | Yes | — |
| `reconcile` | — | Yes | Yes | — | — |
| `resolve_discrepancy` | — | Yes | Yes | — | — |
| `review_lab` | — | Yes | Yes | — | — |
| `record_reading` | — | — | Yes | Yes | — |
| `upload_document` | — | Yes | Yes | Yes | — |
| `confirm_document` | — | Yes | Yes | — | — |
| `send_request` | — | Yes | Yes | — | — |
| `records_request` | Yes | Yes | — | — | — |
| `manage_task` | — | Yes | — | — | — |
| `accept_tasks` | — | Yes | — | — | — |
| `work_task` | — | Yes | Yes | Yes | — |
| `transcribe_voice` | — | Yes | Yes | Yes | — |
| `refer` | — | Yes | — | — | — |
| `ingest` | — | — | — | — | Yes |

Reading patient pages (clinical GET routes) is open to every signed-in role, Admin included (read-only). That rule is written down in `backend/tests/test_route_authorization.py` (`NO_REQUIRE`, "READ: every signed-in role").

Draft steps (edit, approve, reject) also check the draft's type and state in the handler (`routes/drafts.py` `_require_step`). Billing drafts (F12, F13) need `revenue_work`.

## 2. Which patients (data level)

| Rule | Status | Where |
|---|---|---|
| A record is reached only through its own patient: another patient's record answers 404 and is recorded (`other_patient_record`) | Enforced | `routes/common.py` `owned_record`; patient gate `identity.require_browsable_patient` |
| Evidence and source events cited in drafts must belong to the draft's patient (AZ-18) | Enforced | `services/drafts.py` `require_own_events` |
| A patient must be registered in this hospital to be opened | Enforced | `policy.decide_patient` |
| **Staff are limited to patients on their care team (AZ-01)** | **Not built.** Any signed-in staff member can open any registered patient, and `GET /api/patients` lists all of them. | Design: `docs/reports/security/MediBytes_AZ-01_Care_Team_Enforcement_Design.md` |
| Care-team check in log mode: a would-be refusal is recorded for review, nothing is refused | Built, `CARE_TEAM_MODE=off` by default; `log` allowed; any other value stops start-up | `services/care_team.py` `observe` |
| Every named-patient read is recorded (one row per person, patient and minute) | Enforced | `services/read_trail.py` (AZ-06) |

**Decisions blocking AZ-01 (clinical lead and hospital):**

- **D-AZ-01:** enforce care-team limits, or sign a risk acceptance.
- **D-AZ-02:** the authoritative assignment source.
- **D-AZ-03:** behaviour outside the care team.
- **D-AZ-04:** which patients the Admin may open.
- **D-AZ-01a:** the pilot length.
- **D-AZ-01b:** behaviour when the assignment feed is stale.

No enforcing code path exists, on purpose: it cannot be switched on by a configuration mistake.

**Break-glass** (emergency access outside a care team, `POST /api/care-team/break-glass/{patient_id}`):

- a reason of 10–500 characters;
- lasts `BREAK_GLASS_MINUTES` (default 60, **decided**, communicated 31 Dec 2026, signature pending);
- audited;
- reviewed by the Admin within 24 hours (D-AZ-15, communicated, unsigned);
- optional frequency alert of 3 in 24 hours, log only and **off**.

While AZ-01 is not built, break-glass records the emergency but grants nothing extra.

## 3. Which fields (field level)

| Resource | Admin | Senior doctor | Junior doctor | Nurse | Enforced by |
|---|---|---|---|---|---|
| Patient demographics | Read; write at registration (`register_patient`) | Read | Read | Read | `require`; patient gate |
| Clinical record and timeline | Read only | Read; write through approved drafts | Read; write drafts | Read; write readings, medicines given, task work | `require` per action; drafts become record entries only on approval |
| Clinical drafts | Read only | Write, approve, reject | Write (no approval) | — | `require`, `_require_step`, feature schemas (`FEATURE_MODELS`) |
| Billing figures and billing drafts (F12, F13) | Read and write | Hidden | Hidden | Hidden | `routes/hospital.py` `_without_billing`; `routes/drafts.py` (list filtered, detail 404); `services/drafts.py` `REVENUE_DRAFTS` |
| Audit trail | Read (`view_audit`) | — | — | — | `require("view_audit")`; database triggers refuse UPDATE, DELETE and TRUNCATE of audit rows (PostgreSQL) |
| Staff accounts | Issue reset codes, reset authenticators (never their own; password re-entered) | Own account only | Own account only | Own account only | `routes/accounts.py` (`manage_accounts` + `require_recent_password`); own-account routes use the session |

**Always from the server, never from the request body:** the acting user (author, editor, approver and signer names and ids) and the hospital (tenant). A name sent in a body is ignored; tests: `test_foundation.py::test_acting_user_is_recorded_not_taken_from_the_request_body`, `test_role_access_security.py::test_names_sent_in_a_request_body_are_ignored_on_every_draft_and_consent_write`.

**Admin and clinical detail (D-AZ-04, decided, communicated 31 Dec 2026, signature pending):** the Admin keeps read access to the clinical record, seen by opening the patient's profile, as in the table above; the Admin writes no clinical entries. Unknown fields are refused (`extra="forbid"`, answer 422) on every sign-in and account-security request (`routes/auth.py`), the Admin identity-check note, the break-glass declaration and the Admin credit-pack purchase. Every other request body, including all clinical ones, still drops unknown fields rather than refusing them; refusing them needs a check of every client payload first.

## 4. Context used in security decisions

| Factor | Threshold (default) | Action | Owner / status |
|---|---|---|---|
| Session age | 8 hours (`SESSION_MAX_AGE_SECONDS`) | Deny: sign in again | Technical lead; **decided** |
| Idle time | 30 minutes (`SESSION_IDLE_SECONDS`) | Deny: sign in again | Clinical lead; **decided** |
| Password re-entered recently | 5 minutes (`REAUTH_SECONDS`) | Step-up for account management, demo reset, buying credits, own MFA, passkey and session changes | Built and on |
| Password re-entered recently, for clinical signing (D-AZ-14) | 5 minutes, for discharge signing and medicine orders | Step-up, **only when `REAUTH_CLINICAL_SIGNING=on`** (default off) | Clinical lead; **decided: stays off** |
| Failed sign-ins per account or browser | 5 in 15 minutes (`LOGIN_MAX_FAILURES_*`) | Cooldown from 60 s, doubling to 15 min; never a permanent lock | Technical lead; **decided** |
| Failed sign-ins for one account | 10 in 15 minutes | Alert (log only) | **PROVISIONAL** |
| Names tried from anywhere (spraying) | 20 in 10 minutes | Alert (log only) | **PROVISIONAL** |
| Failed second steps | 5 in 10 minutes | Alert (log only) | **PROVISIONAL** |
| A sign-in after failed sign-in attempts on the account | 3 or more counted attempts in the sign-in throttle's current run (wrong passwords, wrong second steps, and right passwords whose second step was not finished; a run ends at a sign-in from a browser not remembered for the account, or 15 quiet minutes after its last failure and any lock); only attempts from browsers not remembered for the account | In-app notice to the owner, one per run (raised if more failures follow; after a remembered browser's sign-in, not repeated within 30 minutes for a run no larger) | Hospital (wording); **PROVISIONAL** |
| Break-glass window | 60 minutes | Access record ends | Clinical lead; **decided** |
| MFA log period (production) | At most 14 days (`MFA_LOG_UNTIL`) | Becomes enforce the next day | Technical lead |

**Not collected, on purpose:** IP address, browser or device details (User-Agent), location and device posture. The Phase 2 decision is "no IP or User-Agent stored", and the web server's access log blanks the client address (`main.py` `AccessLogPrivacy`). So "unusual location or device" checks cannot exist without a new hospital decision, and none is claimed. Time of day is not used.

## 5. System subjects (background jobs and integrations)

| Subject | What it may do | How it is limited |
|---|---|---|
| Hospital system link `sys_hms` (role `integration`) | `ingest` and `run_rules` only | Shared secret checked in constant time (`identity.system_secret_ok`); refused on every other route (`main.py` `_is_system_route`); never a person, cannot sign in |
| Outbound message worker (`integrations/outbox.py`) and task worker (`services/tasks.py`), started by `background.py` | Deliver queued messages; maintain task state | Run inside the server with the application database login: one hospital (row-level security), no DELETE in production. They act on rows a user's request already created and authorized; no user's permissions are taken on. |

The database cannot tell individual users apart. Row-level security separates hospitals; per-user rules live in the application tier (section 1).

## 6. Decisions recorded on 31 December 2026

Communicated on 31 December 2026; each still needs the owner's signature. IDs as in `docs/reports/security/ASVS_5_Reassessment_v2/MediBytes_ASVS_5_Decision_Register.md`.

| ID | Decision | Effect in the code |
|---|---|---|
| D-AZ-01 | Care-team access: pilot in log mode first (option B), enforcement later | Log mode exists (`CARE_TEAM_MODE=log`); not yet switched on, because no assignment source exists yet (D-AZ-02) |
| D-AZ-02 | Assignment source: HMS admission and encounter data (option B) | **Not built.** The HMS link sends FHIR clinical bundles only, with no admissions or staff; MediBytes' own encounters name the attending doctor as display text, not a staff id. Needs the HMS feed's format and how its staff map to MediBytes accounts |
| D-AZ-03 | Outside the team: allow and alert an Admin (option B) | **Not built**; depends on D-AZ-02 (without assignments every opening would alert) |
| D-AZ-04 | The Admin may read clinical records by opening the patient's profile | No change: matches Section 3 |
| D-CL-02 | Idle 30 minutes, break-glass 60 minutes (option A) | No change: the defaults |
| D-AZ-14 | Password re-entry for clinical signing stays off (option B), risk accepted | No change: `REAUTH_CLINICAL_SIGNING=off` |
| D-TL-01 | NFKC password normalisation accepted as a documented deviation from ASVS 6.2.8 (option A) | No change |
| D-TL-02 | Older backup codes stay accepted; no change | No change: `LEGACY_BACKUP_CODES_ACCEPTED=1` |
| D-TL-03 | The previous TOTP step stays accepted (option A) | No change: `TOTP_ACCEPT_PREVIOUS_STEP=1` |
| D-TL-04 | Admin step-up stays as it is (option B), documented | No change: Section 4, "Password re-entered recently" |
| D-TL-07 | Sign-in throttle and session age approved | No change: the defaults. The suspicious-login alert thresholds stay PROVISIONAL |
