# MediBytes – Phase 3 Authentication: Implementation Report (A, B, C)

| | |
|---|---|
| Date | 24 December 2026 |
| Branch | `feat/audit-improvements` (PR #17 into `database`) |
| State | A and B are committed and pushed in checkpoint `f81b478` (with Phase 2). C is an uncommitted working-tree change awaiting approval. Nothing is deployed. |
| Scope | Phase 3 items A (your sessions), B (role changes) and C (secure cookie names) of *MediBytes_Authentication_Security_Assessment_and_Implementation_Plan.md*. D (passkeys) and Phase 4 are not started. |

## 1. Summary

| Item | What staff and operators see | Lead decision |
|---|---|---|
| **A. Your sessions** | "Your sign-in" lists the person's own open sessions: sign-in time, last active, latest end, sign-in method, and which one is this browser. They can end one other session or all others. | Approved: no IP, browser details or device ids; ending sessions needs the 5-minute password check and never ends the current session. |
| **B. Role changes** | The operator runs `python -m app.set_role <user_id> <role>`. The role change, ending that person's sessions and the audit entry happen in one transaction. Any session granted a different role ends at its next request, on every worker. | Approved: operator command only, no Admin screen; the PostgreSQL trigger is deferred. |
| **C. Secure cookie names** | In production the cookies are `__Host-mb_session` and `__Secure-mb_device`. Everyone is signed out once when this is deployed. | Approved: an announced one-time sign-out, no fallback to the old names. |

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

## 3. C: secure cookie names (uncommitted)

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

## 4. Tests actually run

| Run (C, 24 December 2026) | Result |
|---|---|
| Cookie tests only (production, old names, development, outside production) | 17 passed |
| Focused SQLite: Phase 1 hardening, Phase 2 auth, Phase 2 MFA and accounts, local demo login, Phase 3 sessions | 288 passed, 5 skipped, 0 failed |
| PostgreSQL (plain): Phase 1, Phase 2 auth, local demo login, Phase 3 sessions | 232 passed, 4 skipped, 0 failed |
| PostgreSQL clinical schema: same files | 233 passed, 3 skipped, 0 failed |
| PostgreSQL clinical as the restricted application login: same files | 233 passed, 3 skipped, 0 failed |

The full suites were not re-run for C.

**A and B** were tested before the checkpoint:
- SQLite full: 1998 passed, 0 failed.
- PostgreSQL plain full: 1999 passed.
- Focused clinical runs, including the 0015 migration round-trip, and focused restricted-login runs: all passed.
- The clinical full run had six failures: five that predate Phase 1 (`f09` ×2, `f13` ×2, `f16`), and one caused by an earlier, reverted version of C. The test it hit, `test_production_marks_the_device_cookie_secure`, is fixed and passes in every run above.

**Test fix found along the way:**
- The two production-cookie tests failed when run on their own, because the file's autouse fixture clears a table that only exists once the app has started.
- They passed when the whole file ran, because earlier tests had started the app first.
- They now request the `client` fixture. No assertion changed.

## 5. Not done

- D (passkeys) and all of Phase 4.
- Deployment and live HTTPS verification.
- Confirming the production hostname.
- Committing C; this awaits approval.
