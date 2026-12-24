# MediBytes – Phase 3 Authentication: Implementation Report (A, B, C, D)

| | |
|---|---|
| Date | 24 December 2026 |
| Branch | `feat/audit-improvements` (PR #17 into `database`) |
| State | A and B are committed and pushed in `f81b478` (with Phase 2), C in `0909afb`. D is an uncommitted working-tree change awaiting review. **Nothing is deployed, and nothing has been verified on a live HTTPS host.** |
| Scope | Phase 3 items A (your sessions), B (role changes), C (secure cookie names) and D (passkeys) of *MediBytes_Authentication_Security_Assessment_and_Implementation_Plan.md*. Phase 4 is not started. |

## 1. Summary

| Item | What staff and operators see | Lead decision |
|---|---|---|
| **A. Your sessions** | "Your sign-in" lists the person's own open sessions: sign-in time, last active, latest end, sign-in method, and which one is this browser. They can end one other session or all others. | Approved: no IP, browser details or device ids; ending sessions needs the 5-minute password check and never ends the current session. |
| **B. Role changes** | The operator runs `python -m app.set_role <user_id> <role>`. The role change, ending that person's sessions and the audit entry happen in one transaction. Any session granted a different role ends at its next request, on every worker. | Approved: operator command only, no Admin screen; the PostgreSQL trigger is deferred. |
| **C. Secure cookie names** | In production the cookies are `__Host-mb_session` and `__Secure-mb_device`. Everyone is signed out once when this is deployed. | Approved: an announced one-time sign-out, no fallback to the old names. |
| **D. Passkeys** | Staff can add a passkey (security key or phone) under "Your sign-in" and use it after their password instead of an authenticator code. Off until `PASSKEYS_ENABLED=1` with a configured RP ID and origin. | Approved: second factor only; `webauthn` library; current code or backup code to add one once a factor exists; TOTP and backup codes stay; counter rollback refuses and blocks; no shared-PC passkeys without a two-person exception. |

## 2. A and B (committed in `f81b478`)

- **Migration `0015_sessions_phase3`** (after `0014_auth_phase2`). It adds `user_sessions.role` and `user_sessions.auth_method`, both with CHECK constraints, and adds `role_change` and `signed_out_elsewhere` to the allowed `revoked_reason` values. The downgrade restores the 0014 constraint.
- **Role check per request:** `services/auth.py` (`_role_in_force`, `_end_sessions_for_role_change`). The role in force comes from the `users` row in clinical PostgreSQL mode, and from the list in code otherwise. Sessions created before 0015 adopt the role in force. When several requests detect the same change at once, exactly one audit entry (`sessions_revoked_role_change`) is written.
- **Operator command:** `app/set_role.py` calls `auth.change_role`. That function locks the `users` row, updates it, ends the sessions, writes the `role_changed` audit entry (old and new role) and commits, then reloads the role list. It refuses to run outside clinical mode, and it refuses unknown roles and unknown people.
- **Sessions panel:**
  - Endpoints: `GET /api/auth/sessions`, `POST /api/auth/sessions/end` and `POST /api/auth/sessions/end-others`.
  - Sessions are identified by an HMAC handle derived from the stored hash, never the session id. The handle travels in the request body, so it never appears in an audited URL.
  - Another person's handle, or a made-up one, gets 404. The current session gets 400.
  - Audit entry: `session_ended_by_user`.
- **Limitation:** a role changed directly in SQL is still enforced, but the change itself is not audited. Use the command.

## 3. C: secure cookie names (committed in `0909afb`)

### 3.1 Behaviour

| | Production (`MEDIBYTES_ENV=production`) | Everywhere else (including `http://localhost`) |
|---|---|---|
| Session cookie | `__Host-mb_session`; `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain` | `mb_session`; `HttpOnly`, `SameSite=Strict`, `Path=/` |
| Trusted-browser cookie | `__Secure-mb_device`; `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/api/auth/login` | `mb_device`; same flags without `Secure` |
| Old names | Never read | Not applicable |

- The names come from `MEDIBYTES_ENV`, read once at start-up (`auth.SECURE_COOKIES`, `SESSION_COOKIE`, `DEVICE_COOKIE`). Nothing in a request can change them.
- `Secure` follows the same switch, so a production cookie can never be sent without it.
- **Why two prefixes:** `__Host-` stops a sibling subdomain from setting or replacing the session cookie. The trusted-browser cookie needs its narrow path, which `__Host-` forbids, so it uses `__Secure-`.

### 3.2 Files changed

- `backend/app/services/auth.py`: the cookie-name selection.
- `backend/app/main.py`: the session cookie name, an explicit `path="/"`, and `https_only` from the same switch.
- `backend/app/routes/auth.py`: the trusted-browser cookie's `Secure` flag from the same switch.
- `backend/tests/test_phase1_auth_hardening.py`:
  - The production check is now a shared helper, `production_check`, which runs in its own process.
  - Every earlier assertion is kept: `HttpOnly`, `Secure`, `SameSite=Strict`, the path, no `Domain`, HSTS, `no-store` and the logout `Clear-Site-Data`.
  - New: only the prefixed names are sent.
  - New: production never reads the old names. A signed session value works under `__Host-mb_session` and gets 401 under `mb_session`. A trusted-browser value is recognised under `__Secure-mb_device` and ignored under `mb_device`; the security log shows which.
  - New: development keeps the plain names.
  - New: outside production, both cookies stay without `Secure`.
- `backend/tests/test_phase2_auth.py`: `test_production_marks_the_device_cookie_secure` now checks the real production process and expects `__Secure-mb_device` with `Secure`.
- `README.md`: a "Cookie names in production" paragraph.

### 3.3 Deployment impact

1. **One-time sign-out.** Everyone must sign in again after the deploy.
2. **Trusted-browser reset.** Every browser loses its trusted status. Until each browser is trusted again by a successful sign-in, its sign-ins get the stricter limits for an unknown browser. A sign-in waiting for its authenticator code has to start again.
3. **Announcement window.** Announce in advance and deploy at a quiet time, such as a shift change.
4. **Rollback.** Deploy the previous version. This signs everyone out once more and resets trusted browsers again. No data or schema changes either way, and no migration.

### 3.4 Hostname and HTTPS: what was and was not verified

- **Production hostname: not confirmed. This blocks deployment.**
  - The repository does not configure the app's own production domain.
  - The only hostname in it, `product-production-b091.up.railway.app` (`MEDIBYTES_BASE_URL`), is the external MediBytes Transcription API that the app calls, not this app.
  - `netlify.toml` serves a demo-mode frontend with no backend connected.
  - No hostname was invented. The cookie code needs none, because a `__Host-` cookie must not carry a `Domain`.
  - The hostname is needed before deploying, because cookies, and later passkeys (D), are bound to it. Moving to another domain later signs everyone out again.
- **HTTPS and the proxy, from the configuration:**
  - Railway terminates TLS at its edge and forwards plain HTTP to uvicorn.
  - The `Secure` flag is set from `MEDIBYTES_ENV`, not from the request scheme, so it does not depend on proxy headers.
  - The app sends HSTS in production (`security_headers.py`).
  - If the Netlify frontend later proxies `/api` to the backend (as `netlify.toml` describes), the cookies still work, because no `Domain` is set.
- **Not done:** no live HTTPS check and no deployment. After deploying, check on the real host:
  - the browser's cookie list shows `__Host-mb_session` and `__Secure-mb_device` with `Secure`;
  - signing in, signing out and the authenticator step work;
  - HSTS is present.

## 4. D: passkeys as a second factor (uncommitted)

### 4.1 What it does

- A passkey finishes the **existing** pending sign-in step after the right password. It is never a sign-in on its own: without a pending step the passkey endpoints return 401.
- The session still starts through the same `_signed_in`, so the session record and the `sign_in` audit entry say `password_passkey`. That entry now records the method for every way of signing in.
- The authenticator app and backup codes keep working beside passkeys. Anyone with an app or a passkey is asked for a second factor (`mfa.has_second_factor`). Backup codes now also work for someone who has only passkeys.
- The first passkey issues 10 backup codes, the same as first-time authenticator setup, so someone with only a passkey always has a way back in.
- "Your sign-in" lists each passkey: its name, when it was added and last used, the kind, and whether it is blocked. It never shows key material.
- An Admin's "Reset authenticator and passkeys" and `python -m app.reset_mfa` remove every passkey, the authenticator and the backup codes, and end the person's sessions. The 24-hour separation rule (H2) is unchanged.
- Off until `PASSKEYS_ENABLED=1`, and only while `MFA_MODE` is `log` or `enforce`, the same switch as for authenticator setup.

### 4.2 Security controls

| Requirement | How it is met |
|---|---|
| Library | `webauthn==3.1.0` (py_webauthn, Duo Security, BSD-3-Clause, released 18 Dec 2026), pinned. It brings in `cbor2`, `pyasn1`, `pyasn1-modules` and `pyOpenSSL`. The frontend uses the browser's `navigator.credentials` with no package. |
| Registration | A real signed-in session plus the password re-entered in the last 5 minutes. Once the person has an authenticator or a passkey, also a current code or an unused backup code, which is used up. Attestation `none`, resident keys discouraged, user verification preferred. At most 10 passkeys per person. |
| Challenges | 32 random bytes, stored server-side and bound to one person and one purpose (register or sign in). Valid for 5 minutes. Used up by one conditional UPDATE **before** verification, so a replay, a second concurrent request or a failed try never reuses it. Another person's request cannot use or burn it. |
| Origin and RP ID | Only from `WEBAUTHN_RP_ID` and `WEBAUTHN_ORIGINS`, never from the request's Host or Origin header. The library checks the client-data origin, the RP ID hash, user presence and the signature. |
| Fail closed | With passkeys on, start-up refuses: missing values; an IP address; a URL as the RP ID; a shared hosting suffix (`up.railway.app`, `netlify.app` and others in a fixed list); an origin outside the RP ID; `http` anywhere but localhost; `http` or `localhost` in production; a hosting-platform name served from anything other than exactly that host. |
| Ownership | Credential ids are unique per hospital (database constraint and check). The same passkey cannot be registered for a second person, and sign-in only accepts the pending person's own active passkeys. |
| Signature counter | A counter of 0 is accepted. Otherwise the new value must be higher. The comparison runs **after** the signature is verified: the library would compare first, which would let a forged response block someone's passkey. A validly signed response whose counter went back is refused. The passkey is set to `review` (blocked, never offered again), with an audit entry `passkey_blocked_for_review` and the security event `passkey_counter_rollback`. Admins see "N passkey(s) blocked for review" and resolve it with the reset. |
| Throttle | Every passkey response is counted in the shared sign-in throttle (account and device), exactly like a code. Failures write `mfa_failed`. |
| Removal | One's own passkey: the password re-entered, then the person's other sessions end (reason `passkey_removed`, as for a password change) while this one stays. Audited. Another person's passkey id gets 404. Rows are marked removed, never deleted. |
| Shared ward computers | Registration asks for `cross-platform` (security key or phone) with hints `security-key` and `hybrid`. A response reported as `platform`, or not reported at all, is refused (403, event `passkey_policy_refused`) unless the person has a recorded exception. |
| Exceptions | `python -m app.passkey_exception <user_id> allow --it-approver … --department-approver … --reason …` requires two different named approvers and a reason (also a database CHECK), and is audited with them. `withdraw` removes that person's computer-stored passkeys and, if any, ends their sessions. |
| No secrets | Only the public key, counter, credential id and browser-reported metadata are stored. The user handle sent to authenticators is a keyed hash, not the staff id. No key material appears in responses, audit entries or the security log. |

### 4.3 Migration `0016_passkeys` (after `0015_sessions_phase3`)

- **`passkey_credentials`:**
  - Status `active`, `review` or `removed`, with CHECKs tying `removed_at` and `removed_reason` (`user`, `mfa_reset`, `policy`) to the status, and `flagged_at` to `review`.
  - Unique `(tenant_id, credential_id)`; credential id 1–1023 bytes.
- **`passkey_challenges`:** purpose `register` or `sign_in`, 32-byte challenge, `expires_at > created_at`, `used_at`.
- **`passkey_exceptions`:** the per-person allowance, its two approvers and the reason, with a CHECK that an allowance names two different people.
- **`user_sessions`:** `auth_method` now allows `password_passkey`, and `revoked_reason` allows `passkey_removed`. The downgrade restores the 0015 constraints `NOT VALID`.
- **Security:**
  - All three tables have tenant row-level security, enabled and forced, the same as 0014.
  - The restricted application login gets SELECT, INSERT and UPDATE on them through the existing provisioning, which grants on every table with `tenant_id`. There is still no DELETE in production.
  - `docs/postgresql/clinical-db/schema.sql` mirrors the tables; its RLS loop covers them.
  - The import tool and the migration tests now pin `0016_passkeys`.

### 4.4 Production configuration

| Setting | Value |
|---|---|
| `PASSKEYS_ENABLED` | `1` to switch on; default off |
| `MFA_MODE` | `log` or `enforce` (passkeys are a second factor) |
| `WEBAUTHN_RP_ID` | The approved host name, e.g. the hospital's custom domain. **Not yet known.** |
| `WEBAUTHN_ORIGINS` | `https://<that host>` (or a subdomain of a custom-domain RP ID) |
| `WEBAUTHN_RP_NAME` | Optional; default `MediBytes` |

- **The RP ID binds every passkey.** Changing the domain later makes every registered passkey useless. Staff then sign in with their authenticator app or a backup code and register again.
- Choose the final domain before switching passkeys on. On a hosting platform's own name (e.g. `<site>.up.railway.app`) only that exact host is accepted.

### 4.5 Deployment and rollback

- **Deploying:**
  - Run migration 0016 with the owner login, then re-run the role provisioning so the application login gets its grants on the three new tables.
  - Nothing changes for staff until `PASSKEYS_ENABLED=1` is set with valid values.
- **Rolling back (switching passkeys off):**
  - `PASSKEYS_ENABLED=0` stops passkeys being offered or accepted.
  - People with a passkey are still asked for a second factor and use their authenticator app or a backup code. Everyone with a passkey has backup codes: the first passkey issues them.
  - A full code rollback should keep migration 0016 in place. Downgrading drops the passkey tables and every registered passkey.

### 4.6 Known limitations

1. **The kind of passkey is reported by the browser.** With attestation `none` the server cannot prove whether a passkey lives in a security key, a phone or the computer. The shared-computer rule is enforced on what the browser reports, so a modified browser could misreport it. Making it a hardware guarantee would need attestation and an authenticator allow-list (an approval decision).
2. **Removing one's last second factor needs more than the password** (lead decision, 24 December 2026). When the person has no authenticator app and this is their only passkey, removal also needs one of: a current authenticator code, an unused backup code (used up), or the passkey itself through a fresh single-use challenge (`POST /api/auth/passkeys/confirm-options`). Wrong attempts count in the shared throttle and record `MFA_FAILED`. With another second factor left, the re-entered password is still enough. After removal of the last factor, sign-in is password-only while `MFA_MODE=log`; under `enforce`, required roles set up an authenticator again at their next sign-in.
3. **Browser gesture rules.** If the password prompt appears between "Add passkey" and the browser's passkey dialog, some browsers (notably Safari) may refuse the dialog as not started by a click. The person clicks "Add passkey" again; the password stays confirmed for five minutes.
4. **No automated browser test.** The software authenticator in the tests produces real WebAuthn responses verified by the real library, but no real browser or authenticator was used.
5. **Used challenges are never purged** in production (no DELETE), like throttle rows. They are small and inert.
6. **Shared-hosting suffix list.** The list is fixed, not the full Public Suffix List; a custom domain avoids the question.

## 5. Tests actually run

### 5.1 D (passkeys), 24 December 2026

| Run | Result |
|---|---|
| Focused passkey tests, `test_phase3_passkeys.py` (26 tests), final version | SQLite 25 passed + 1 skipped (PostgreSQL-only); PostgreSQL plain 25 passed + 1 skipped; clinical as superuser 26 passed; clinical as the restricted login 26 passed |
| Related Phase 1/2/3 and audit tests (Phase 1 hardening, Phase 2 auth, Phase 2 MFA and accounts, Phase 3 sessions, local demo login, Phase 5 audit, role permissions, error text) | First run: 455 passed, 10 skipped, 9 failed, all exact response-body comparisons (below). After updating them, the two affected files re-run: 72 passed, 4 skipped, 0 failed. All of them also pass in the full suites. |
| Full SQLite suite | 2025 passed, 65 skipped, **0 failed** |
| Full PostgreSQL, plain schema | 2026 passed, 64 skipped, **0 failed** |
| Full PostgreSQL, clinical schema (superuser login) | 2071 passed, 13 skipped, 6 failed: the **5 known failures that predate Phase 1** (`test_f09_discharge` ×2, `test_f13_leakage` ×2, `test_f16_timeline`) plus 1 new passkey test, fixed (below) |
| Restricted application login: the CI job's file list plus every auth test file (Phase 1/2/3, passkeys, login lock) | 575 passed, 8 skipped, **0 failed** |
| Frontend type check (`tsc -b`) and production build (`npm run build`) | Both passed; the bundle-size warning predates D |

**Last-second-factor protection, re-run after the change (24 December 2026).** Focused runs only, not the full suites: `test_phase3_passkeys.py` (now 28 tests, 2 new and 1 updated), `test_phase2_mfa_and_accounts.py`, `test_phase3_sessions.py`, `test_phase1_auth_hardening.py`.

| Run | Result |
|---|---|
| SQLite | 135 passed, 5 skipped, 0 failed |
| PostgreSQL plain | 135 passed, 5 skipped, 0 failed |
| PostgreSQL clinical (superuser login) | 137 passed, 3 skipped, 0 failed |
| PostgreSQL clinical, restricted application login | 137 passed, 3 skipped, 0 failed |
| Frontend `tsc -b` and `npm run build` | Both passed |

**Test fixes found by the PostgreSQL runs** (test bugs, not product bugs; no assertion was removed or weakened):
- `test_passkey_tables_have_forced_tenant_row_level_security` checked that another hospital sees no passkey rows. The clinical job connects as the `postgres` superuser, which bypasses row-level security by design, so it saw the rows. Now:
  - the forced-RLS flags and policy are checked for every login;
  - the cross-hospital check runs for any login subject to RLS;
  - and the test asserts the restricted application login is subject to it, so that case cannot be skipped silently.
  - It passed as the restricted login in every run.
- `test_a_passkey_finishes_the_pending_sign_in_and_is_recorded` picked "the newest" session by timestamp and "the last" audit entry from an unordered query. Two sign-ins can share a timestamp, and PostgreSQL returns rows in no fixed order. The test now checks the methods of the person's open sessions as a set, and orders audit entries by the chain sequence. It passes in all four modes.

The full suites ran before these two test fixes (and before two small code fixes from the security review: the credential-id length CHECK relaxed to 1–1023 bytes, and a concurrent duplicate registration answered as "already registered" instead of a server error). The focused passkey file was re-run after all of them in all four modes, as above.

**Expected-body updates to Phase 2/3 tests** (still exact comparisons, not loosened):
- The verify step now answers `{"mfa": "verify", "passkey": false|true}`.
- `GET /api/auth/mfa` adds `has_second_factor`, `passkeys_available` and `passkey_on_this_computer_allowed`.
- 8 assertions in `test_phase2_mfa_and_accounts.py` and 1 in `test_phase3_sessions.py` were updated to the new exact bodies.

### 5.2 C (secure cookie names)

| Run (24 December 2026) | Result |
|---|---|
| Cookie tests only (production, old names, development, outside production) | 17 passed |
| Focused SQLite: Phase 1 hardening, Phase 2 auth, Phase 2 MFA and accounts, local demo login, Phase 3 sessions | 288 passed, 5 skipped, 0 failed |
| PostgreSQL (plain): Phase 1, Phase 2 auth, local demo login, Phase 3 sessions | 232 passed, 4 skipped, 0 failed |
| PostgreSQL clinical schema: same files | 233 passed, 3 skipped, 0 failed |
| PostgreSQL clinical as the restricted application login: same files | 233 passed, 3 skipped, 0 failed |

The full suites were not re-run for C.

### 5.3 A and B

Tested before the checkpoint:
- SQLite full: 1998 passed, 0 failed.
- PostgreSQL plain full: 1999 passed.
- Focused clinical runs, including the 0015 migration round-trip, and focused restricted-login runs: all passed.
- The clinical full run had six failures: five that predate Phase 1 (`f09` ×2, `f13` ×2, `f16`), and one caused by an earlier, reverted version of C. The test it hit, `test_production_marks_the_device_cookie_secure`, is fixed and passes in every run above.

**Test fix found during C:**
- The two production-cookie tests failed when run on their own, because the file's autouse fixture clears a table that only exists once the app has started.
- They passed when the whole file ran, because earlier tests had started the app first.
- They now request the `client` fixture. No assertion changed.

## 6. Decisions and blockers

**Needs a lead decision:**

1. **Removing one's last passkey: decided and implemented** (24 December 2026). The lead approved requiring a current code, a backup code or the passkey itself to remove the last remaining second factor. See limitation 2 in section 4.6 and the tests in section 5.1.

**Blockers before production:**

2. **Production hostname.** Still not confirmed. C's cookies and D's `WEBAUTHN_RP_ID` and `WEBAUTHN_ORIGINS` depend on it. Passkeys stay off until it is set, and start-up refuses to enable them without it.
3. **Deployment and live verification.** None of A, B, C or D is deployed. Nothing has been checked on a real HTTPS host, or with a real browser and authenticator: Windows Hello, a security key, or a phone over hybrid.
4. **Shared-computer enforcement** rests on what the browser reports (section 4.6, limitation 1). A hardware guarantee would need attestation and an authenticator allow-list, a separate approval.

## 7. Not done

- All of Phase 4.
- Deployment and live HTTPS verification (section 6).
- Confirming the production hostname.
- Committing D; this awaits review and approval.
- **Implementation and automated tests are not production deployment or live verification.**
