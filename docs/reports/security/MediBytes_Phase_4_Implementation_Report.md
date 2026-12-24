# MediBytes Phase 4: Advanced Security, Implementation Report

| | |
|---|---|
| Date | 24 December 2026 |
| Branch | `feat/audit-improvements` (uncommitted working tree on top of `cc037d1`) |
| State | Implemented and tested locally. **Not committed, not deployed.** |
| Scope | Phase 4 of *MediBytes_Authentication_Security_Assessment_and_Implementation_Plan.md*: suspicious-login detection and SIEM readiness; password pepper and KMS readiness; care-team (ABAC) readiness; WAF and bot protection. |

## 1. Summary

| Feature | Status | Notes |
|---|---|---|
| Suspicious-login detection (per-account failures, password spraying, MFA bursts, passkey counter rollback) | **Implemented, log only** | Never blocks, locks or notifies. Thresholds are provisional settings. |
| Alert de-duplication across workers | **Implemented** | One alert per rule and name (or hospital-wide) per window, claimed in the database. |
| SIEM integration | **Configuration-ready** | One JSON object per line on standard error; forwarding examples in 2.4. No SIEM chosen. |
| Password pepper (encrypted Argon2id hash, key ids, rotation, seal/unseal command) | **Implemented, off by default** | On when `PASSWORD_PEPPER_KEY` is set. Reversible with the key. |
| KMS for the pepper key | **Configuration-ready** | `KeyProvider` interface; the environment provider is the interim one. No KMS chosen. |
| Care-team assignments, break-glass, would-be-denial review | **Implemented, log only** (`CARE_TEAM_MODE=off` by default) | Nobody is refused. No enforcing mode exists. |
| Care-team enforcement, list/search/dashboard filtering | **Blocked** | Needs clinical approval and real assignment data (section 4.6). |
| WAF and bot protection | **Blocked: runbook only** | Needs the cloud provider and the production hostname (section 5). |

Migrations: `0017_security_alerts` (one table) and `0018_care_team` (three tables), each with forced tenant row-level security, mirrored in `docs/postgresql/clinical-db/schema.sql`. No existing table, policy or approved rule was changed. No IP address or User-Agent is stored anywhere (approved Phase 2 decision).

## 2. Task 1: suspicious-login detection (log only)

### 2.1 Rules

| Rule | Fires when | Default (provisional) | Setting (0 turns it off) |
|---|---|---|---|
| `account_failures` | one typed name fails N times within the window. Wrong passwords and attempts refused while throttled both count, because the throttle's cooldown otherwise keeps the count below 10. | 10 in 15 minutes | `SECURITY_ALERT_ACCOUNT_FAILURES`, `SECURITY_ALERT_ACCOUNT_WINDOW_SECONDS` |
| `password_spraying` | M different names fail within the window | 20 names in 10 minutes | `SECURITY_ALERT_SPRAY_ACCOUNTS`, `SECURITY_ALERT_SPRAY_WINDOW_SECONDS` |
| `mfa_failures` | one account gives N wrong authenticator codes, backup codes or passkeys within the window | 5 in 10 minutes | `SECURITY_ALERT_MFA_FAILURES`, `SECURITY_ALERT_MFA_WINDOW_SECONDS` |
| `passkey_counter_rollback` | every time (the passkey is already blocked for review) | always | — |
| `break_glass` | every break-glass declaration (Task 3) | always | — |

### 2.2 Design

- **Sources:** the existing security events (`services/security_events.py`). No new data is collected. A typed name is identified only by its existing keyed fingerprint (`name_fp`).
- **Shared counters:** the `security_alert_counters` table holds one row per rule and subject. Each failure is one conditional `UPDATE`. An alert is *claimed* by a conditional `UPDATE` of `last_alert_at`, so exactly one worker writes it. The rule then stays quiet for that subject until its window has passed. Only `SELECT`, `INSERT` and `UPDATE` are used, which matches the restricted production login (no `DELETE`).
- **Off the request path:** detection runs on one background thread per process, fed by a bounded queue (10,000). A sign-in only queues its event, with the time and request id taken at that moment.
  - The first version ran in the request path. Under 20 simultaneous sign-ins it ran out of database connections (`QueuePool limit ... reached`), found by `test_phase2_auth.py::test_simultaneous_wrong_attempts_from_one_trusted_browser_get_exactly_its_limit` on PostgreSQL. It was fixed before this report and covered by `test_a_sign_in_never_waits_for_detection`.
- **Never decides anything:** every error is swallowed and a sign-in is answered exactly as before. Tests prove the throttle's answers (401/429) are unchanged and the right password still signs in.

### 2.3 Alert format (the SIEM contract)

One JSON object per line on the `medibytes.security` logger (standard error), next to the existing events:

```json
{"ts":"2026-12-24T05:14:01+00:00","event":"alert","rule":"account_failures","severity":"high","tenant":"demo_hospital",
 "mode":"log_only","request_id":"94e609b54b26057b","name_fp":"67f14941bdf3","count":10,"threshold":10,"window_seconds":900}
```

| Field | Meaning |
|---|---|
| `event` | always `alert` (other lines are the underlying events: `sign_in_failed`, `mfa_failed`, `care_team_would_deny`, …) |
| `rule`, `severity` | as in 2.1; `critical` for passkey counter rollback, otherwise `high` |
| `mode` | `log_only` (nothing was blocked) |
| `name_fp` / `account` | typed-name fingerprint (per-name rule) or account id (MFA, passkey, break-glass) |
| `count`, `names`, `threshold`, `window_seconds`, `minutes` | rule-specific |
| `request_id` | the request that crossed the threshold; matches the audit context |

Never written: a password, code, typed name, cookie, session id, token, key, IP address, User-Agent or patient id.

### 2.4 SIEM integration

The integration interface is the line format above on standard error. Any collector that reads container output can forward it. Nothing in the app calls out (no outbound dependency without hospital approval).

- **Platform log drain** (Railway, Render, Fly, ECS/CloudWatch, Azure Container Apps, GKE): forward the service's logs to the SIEM's HTTP or syslog intake, filtered on `"event":"alert"` (or all `medibytes.security` lines).
- **Vector** (example only, endpoint and token to be supplied):

  ```toml
  [sources.app]      type = "docker_logs"
  [transforms.parse] type = "remap"   inputs = ["app"]  source = '. = parse_json!(.message)'
  [transforms.alerts] type = "filter" inputs = ["parse"] condition = '.event == "alert"'
  [sinks.siem]       type = "http"    inputs = ["alerts"] uri = "${SIEM_URL}" encoding.codec = "json"
                     auth.strategy = "bearer" auth.token = "${SIEM_TOKEN}"
  ```

- **Fluent Bit:** `[INPUT] tail` or `forward`; `[FILTER] parser json`; `[FILTER] grep Regex event ^alert$`; `[OUTPUT] http`, `splunk` or `syslog`.
- **In-process:** a Python `logging.Handler` attached to `logging.getLogger("medibytes.security")` receives every line. That is the hook for a future direct integration, which needs approval because it is an outbound call.
- **SIEM-side rules to configure:**
  - page on `severity=critical`;
  - ticket on `account_failures` / `mfa_failures`;
  - incident on `password_spraying`;
  - review every `break_glass` against the audit trail.

### 2.5 Limitations

- An event queued when a process stops is lost (daemon thread). A flood beyond 10,000 queued events drops the rest uncounted (marked `shortcut:` in the code).
- Counter rows grow with the number of distinct names typed, as `login_throttle` already does. The restricted login cannot delete them, so pruning is an operator task.
- The per-name window restarts after its first failure ages out (a fixed window, not a sliding one).
- No location or device signals: storing IP or User-Agent was refused in Phase 2. "Impossible travel" detection is therefore not possible without revisiting that decision.

## 3. Task 2: password pepper and KMS readiness

### 3.1 Design and consequences

Two designs were considered. The chosen one encrypts the Argon2id hash.

| | **Encrypt the hash (chosen)** | HMAC the password before Argon2 |
|---|---|---|
| Switching on | Seals every existing hash at once, without any password | Only at each person's next sign-in; dormant accounts stay unpeppered |
| Rotation | Re-seal everything with the old key still configured | Needs every password again |
| Way back | `unseal` restores the exact original hashes | Impossible without every password |
| Protection if the DB leaks without the key | Hashes cannot be attacked | Same |

Stored format: `pep1$<key id>$<base64url(nonce ‖ AES-256-GCM(argon2 hash))>`. It is authenticated with the hospital id and the account id, so a sealed hash cannot be moved to another account. Argon2id stays the real password protection underneath.

- **Off** while `PASSWORD_PEPPER_KEY` is unset: hashes are written and read exactly as before.
- **On:** new hashes are sealed; a plain hash still signs in and is sealed at that sign-in; `python -m app.password_pepper seal` seals the rest at once.
- **Fail closed:**
  - a sealed hash whose key is missing, wrong or tampered with never matches, at the cost of a wrong password;
  - `PASSWORD_PEPPER_REQUIRED=1` refuses to start without the key;
  - a malformed key refuses to start.
  - Messages name variables, never values.
- **Keys:** base64 of 32 random bytes, with an id (`PASSWORD_PEPPER_KEY_ID`, default `p1`) and retired keys in `PASSWORD_PEPPER_PREVIOUS_KEYS` (`id:base64,...`), exactly as `MFA_ENCRYPTION_KEY`. Keys are never logged, printed or returned.
- **KMS:**
  - `services/password_pepper.py` defines `KeyProvider` (`current()`, `get(key_id)`); `EnvironmentKeys` is the interim provider.
  - A KMS client implementing those two methods is installed with `set_provider()`. Typical approach: a data key decrypted by the KMS at start-up and held in memory.
  - Installing a non-environment provider turns the pepper on.
  - No KMS provider is configured or invented here.

### 3.2 Operator runbook

1. **Generate a key:**

   ```
   python -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"
   ```

   Store it in the secret manager, plus an **offline backup** (two people, sealed envelope or HSM backup), as for `MFA_ENCRYPTION_KEY`.
2. **Switch on:**
   - set `PASSWORD_PEPPER_KEY` (and optionally `PASSWORD_PEPPER_KEY_ID`) on every worker, then deploy;
   - run `python -m app.password_pepper seal`, then `status`. Expected: only `sealed:p1`.
   - Then set `PASSWORD_PEPPER_REQUIRED=1`.
3. **Rotate:**
   - new key as `PASSWORD_PEPPER_KEY` with a new id; the old one goes in `PASSWORD_PEPPER_PREVIOUS_KEYS`; deploy;
   - run `seal` (re-seals under the new id), then `status`;
   - only then remove the old key.
4. **Recover / switch off:** `unseal` (restores plain Argon2id while the key exists), `status` shows only `plain`, then unset the key.
5. **Key loss** (no backup): no sealed password can be checked.
   - Every person needs an Admin reset code (`services/password_reset.py`, which needs no old password). Admins themselves need the operator command `python -m app.set_password`.
   - MFA and passkeys are unaffected.
   - **This is the risk that makes the offline backup mandatory before step 2.**

Sealed hashes are bound to the hospital id (`TENANT_ID`) and the account id. Before changing either, or moving password hashes to another hospital's database, run `unseal`, and seal again afterwards.

The command never overwrites a hash it cannot open (it reports `cannot_open` and exits 1). It checks that every converted value opens again before writing, runs in one transaction, and writes an audit entry with counts only.

## 4. Task 3: care-team (ABAC) readiness, log only

### 4.1 What is evaluated

With `CARE_TEAM_MODE=log`, every request to a clinical module that **names** a patient is checked:
- the requests are those going through the existing `require_browsable_patient` gate;
- "names" means a `{patient_id}` path parameter or an `X-Patient-Id` header; the default demo patient is never assumed;
- only for roles in `CARE_TEAM_ROLES` (provisional: senior doctor, junior doctor, nurse; Admin not evaluated).

The person is on the care team if any of these is active now:

| Grant | Matches |
|---|---|
| patient assignment (`primary` or `cross_cover`) | that patient |
| encounter assignment | any encounter of that patient |
| ward assignment | a patient with an **active** stay on that ward (not discharged) |
| break-glass | that patient, until it expires |

Assignments have `starts_at`, optional `ends_at` (time-limited cross-cover) and `revoked_at`. When nothing applies:
- the request continues unchanged;
- a would-be denial is counted in `care_team_observations` (one row per person and patient);
- the first one also writes a `care_team_would_deny` security event naming the account only.

Patient ids stay in the database, never in logs. Existing behaviour is untouched: unregistered patients are still refused (403), other patients' records still answer 404, and there is **no enforcing mode** (`CARE_TEAM_MODE` accepts only `off` or `log`; anything else refuses to start).

### 4.2 Schema (migration `0018_care_team`, PostgreSQL with forced tenant RLS)

- `care_team_assignments`: user, scope (`patient` | `encounter` | `ward`), target, kind, starts/ends/revoked, `granted_by`, reason, with CHECKs. Foreign key to `users`.
- `break_glass_access`: user, patient, reason (10–500 characters), started/expires.
- `care_team_observations`: user, patient, first/last seen, hits. Uses only `INSERT`/`UPDATE`.

### 4.3 Break-glass

`POST /api/care-team/break-glass/{patient_id}` with `{"reason": "..."}`:
- only for roles in `CARE_TEAM_ROLES`;
- the patient must be registered (the existing gate);
- refused with 409 while the mode is `off`.

It is valid for `BREAK_GLASS_MINUTES` (provisional 60). Each one writes:
- an audit entry `break_glass` (patient, reason, minutes), in the tamper-evident chain;
- a `break_glass` alert (account and minutes only).

### 4.4 Review and assignment

- `GET /api/care-team/review`: Admin only; the would-be denials, most recent first.
- `python -m app.care_team assign <user> patient|encounter|ward <target> --granted-by NAME [--kind cross_cover] [--hours N] [--reason TEXT]` and `revoke <id>`: audited. This is the interim way to load pilot assignments, because who assigns in the app is a clinical decision.

### 4.5 Access review: every way to reach patient data

| Entry point | Today | Under enforcement (proposal, not built) |
|---|---|---|
| Patient-scoped clinical routes (`/patients/{id}`, `/state`, `/consents`, `/timeline`, `/progress`, notes, orders, medications, documents, ICU flow sheet, drafts, investigations, referrals…) | Gate checks a registered patient; **log mode evaluates care team** | Refuse, with a break-glass offer |
| Patient drawer / header (`/patients/{id}`, `/state`) | Same gate; evaluated | Same |
| Patient list and search (`/hospital/patients`, hospital-level) | All patients for every role; **not evaluated** | Filter to the care team, plus a "search all with break-glass" path |
| Dashboards (`/dashboard`, `/hospital/dashboard`, insights) | Cohort-wide counts; not evaluated | Decide: counts may stay cohort-wide; patient rows filtered |
| Recent patients (`/recent-patients`) | Own list; names no patient; not evaluated | Drop entries no longer on the care team |
| Platform `/patients` (registration) | Not evaluated | Decide who registers |
| Tasks, alerts, nursing queues | Per role; not evaluated | Filter by assignment or ward |

### 4.6 Decisions needed from the clinical lead (checklist)

- [ ] **Source of truth for assignments:** admitting consultant, ward rosters, theatre lists, or an integration (HIS/ADT). Who may assign in the app, and is it audited per change?
- [ ] **Roles in scope:** do Admins, pharmacy, billing and other roles get exemptions, or purpose-specific access?
- [ ] **Ward rule:** does a ward assignment cover only patients currently on the ward, or recent discharges too (for how long)?
- [ ] **Cross-cover and nights:** default length of cross-cover; automatic grants for the on-call team?
- [ ] **Break-glass:** who may use it; length (provisional 60 minutes); is the reason free text or a list; who reviews, and how fast?
- [ ] **Response when refused:** 403 with a break-glass offer, or 404 as for other patients' records today (the approved Phase 3 rule)?
- [ ] **Lists, search and dashboards:** filtered, or cohort-wide with patient rows filtered?
- [ ] **Rollout:** how long in log mode, and what level of would-be denials is acceptable before enforcing, per ward?
- [ ] **Emergency department and new admissions** before an assignment exists.

## 5. Task 4: WAF and bot protection runbook (provider-neutral)

**Status: pending.** Applying this needs the cloud provider and the production hostname (the same blocker as passkeys). Nothing is deployed.

### 5.1 Principles

- **The hospital shares one public IP.** No aggressive per-IP blocking: a per-IP lock is a hospital-wide outage. The app already throttles per account and per trusted browser (`services/login_limits.py`) and deliberately has no per-IP counter.
- **No CAPTCHA or third-party challenge** without explicit hospital approval (an outbound dependency that sends staff data to a third party).
- **Allowlist first:** the hospital's egress IP(s) are exempt from rate rules, never from managed rules.
- Start every rule in **count/log mode** for two weeks, review, then block.

### 5.2 Recommended rules

| # | Rule | Action | Threshold (starting point) |
|---|---|---|---|
| 1 | Provider managed core rule set (OWASP CRS equivalent), plus SQLi/XSS, known bad inputs, Log4j/Java and PHP sets | Block after a count period | — |
| 2 | Managed IP reputation / anonymous proxy lists | Block | — |
| 3 | Restrict methods: only GET/POST/PUT/PATCH/DELETE/OPTIONS on `/api/*`; deny TRACE and CONNECT | Block | — |
| 4 | Body size above the app limit on `/api/*` (except the file upload route's own limit) | Block | match `BodyLimitMiddleware` |
| 5 | `POST /api/auth/login*`, `/api/auth/reset` from **non-hospital** IPs | Rate-limit | e.g. 300 per 5 min per IP |
| 6 | Same routes from the **hospital** IP(s) | Count only | alert above 2,000 per 5 min |
| 7 | All `/api/*` from non-hospital IPs | Rate-limit | e.g. 3,000 per 5 min per IP |
| 8 | Bot control: verified bots allowed, unverified automation **counted** (no challenge) on `/api/*` | Count | — |
| 9 | Geo: count requests from outside the hospital's country (block only if the hospital approves) | Count | — |
| 10 | TLS 1.2+ only, HSTS, and `X-Forwarded-For` set by the edge only (the app never trusts it for security decisions) | Edge config | — |

### 5.3 Example (generic; translate to the chosen provider)

```yaml
# Pseudocode; not a deployable file.
rules:
  - name: login-rate-external
    match: { path_prefix: ["/api/auth/login", "/api/auth/reset"], method: POST, source_not_in: $HOSPITAL_EGRESS_IPS }
    rate: { limit: 300, period: 300s, key: ip }
    action: block           # start as: count
  - name: login-rate-hospital
    match: { path_prefix: ["/api/auth/login"], source_in: $HOSPITAL_EGRESS_IPS }
    rate: { limit: 2000, period: 300s, key: ip }
    action: count           # never block the hospital
  - name: managed-core
    managed: [core, sqli, xss, known-bad-inputs, ip-reputation]
    action: block           # after the count period
logging: { destination: SIEM, fields: [rule, action, path, status], exclude: [cookies, authorization, body] }
```

### 5.4 Monitoring and verification

- WAF logs go to the same SIEM (section 2.4), **without** cookies, `Authorization` headers or request bodies.
- Dashboards: blocks by rule; counted login rate by source (hospital vs external); top paths with 4xx/5xx.
- **Verification after deployment:**
  1. A normal sign-in, MFA, passkey and patient workflow from the hospital network is never blocked.
  2. `curl` from an external network: about 300 login attempts in 5 minutes hit the rate rule; the app's own throttle still answers 401/429 below it.
  3. A test SQLi string in a query is blocked by the managed rules.
  4. TRACE is refused.
  5. HSTS and TLS settings check out on an external TLS scanner.
  6. WAF logs reach the SIEM without cookies.
  7. Load test from the hospital IP at peak shift-change volume with no blocks.

## 6. Tests

All runs are focused, as instructed (no full suites). The results are in section 6.1 and the final response.

- New: `test_phase4_security_alerts.py` (14), `test_phase4_password_pepper.py` (10), `test_phase4_care_team.py` (13).
- Regression set: Phase 1 hardening and security, Phase 2 auth and MFA/accounts, Phase 3 sessions, passkeys and patient access, login-lock eviction, Phase 4 RLS, clinical DB review, Recent patients.

### 6.1 Results

| Run | Result |
|---|---|
| SQLite, the whole focused set (14 files) | 435 passed, 43 skipped, 0 failed |
| PostgreSQL plain / clinical / restricted login, the whole focused set | 433 / 471 / 471 passed, **4 failed each**: care-team tests. On PostgreSQL the first-sighting insert's row count is not reliable, so a first sighting was counted as a repeat. Fixed by using `RETURNING`. |
| After that fix: Phase 4 files plus Phase 3 patient access, on PostgreSQL plain, clinical and restricted login | 111 passed in each, 0 failed |
| After that fix: care team plus patient access, on SQLite | 87 passed, 1 skipped, 0 failed |
| Earlier, before detection moved off the request path: the regression set on PostgreSQL plain | 1 failed (`test_simultaneous_wrong_attempts_from_one_trusted_browser_get_exactly_its_limit`, connection pool exhausted). Fixed (section 2.2); that test and the alert tests then passed twice in a row on PostgreSQL. |

The full suites were not run, as instructed. The 5 known clinical-schema failures that predate Phase 1 are in files outside this set.

## 7. Decisions and blockers

| # | Item | Owner |
|---|---|---|
| 1 | Alert thresholds (2.1) and the SIEM product and transport | Security lead |
| 2 | Pepper: approve the encrypt-the-hash design, key custody and offline backup, then the KMS provider | Security lead / IT |
| 3 | Care-team checklist (4.6) and verified assignment data before any enforcement | Clinical lead |
| 4 | Cloud provider and production hostname (WAF, KMS, SIEM transport, passkeys) | IT / management |
| 5 | Any CAPTCHA or outbound alerting (email, pager) | Hospital approval |
| 6 | Location-based detection would need IP/User-Agent storage, refused in Phase 2 | Lead (only if revisited) |
