# MediBytes – Phase 1 Authentication Hardening: Implementation Report

| | |
|---|---|
| Date | 23 December 2026 |
| Branch | `feat/audit-improvements` (PR #17 into `database`), base commit `1a596f8` |
| State | Committed and pushed as `a7d7849` (24 December 2026). Not deployed. |
| Scope | Phase 1 only, as approved in *MediBytes_Authentication_Security_Assessment_and_Implementation_Plan.md*. No Phase 2 or later work. |

## 1. Summary

All six Phase 1 tasks are implemented and covered by 34 new automated tests. Every full test suite was run after the final change:
- **SQLite:** no failures.
- **PostgreSQL plain schema:** no failures.
- **PostgreSQL restricted application login:** no failures.
- **PostgreSQL clinical schema:** 5 failures. They also occur on the unchanged base commit, and their causes have nothing to do with Phase 1 (section 5).

The final review found and fixed three problems:
1. An idle session could be revived if `SESSION_IDLE_SECONDS` were raised later.
2. The first idle-session design crashed on the clinical schema, because that schema does not accept an "idle" end reason.
3. A long consultation recording could be lost at upload.

These items still need approval or checking before release:
- The 30-minute idle limit is provisional and needs the clinical lead's approval.
- Live production checks (section 7) have not been done.

## 2. What was implemented

| Task | Implementation | Main files |
|---|---|---|
| 1. Idle timeout | The server ends a session after `SESSION_IDLE_SECONDS` with no activity (default 1800 s, provisional). This is checked in the central session check, so it covers every protected route. Activity is written at most once a minute. The 8-hour absolute limit is unchanged. Requests the page sends while nobody has used it for a minute carry `X-MediBytes-Background: 1`. They are checked as normal but do not count as activity. That header can only withhold activity, never add it. A consultation recording in progress counts as activity. | `backend/app/services/auth.py`, `backend/app/main.py`, `backend/app/config.py`, `frontend/src/activity.ts`, `frontend/src/api.ts`, `frontend/src/components/VoiceInput.tsx` |
| 2. Caching and logout | Every `/api/` response, including errors and 401s, carries `Cache-Control: no-store`. Logout sends `Clear-Site-Data: "cache"`. The app already removes the open patient and the recent-patient list on sign-out and on any 401. | `backend/app/main.py`, `backend/app/security_headers.py`, `backend/app/routes/auth.py` |
| 3. Security event logging | Failed (401), throttled (429) and busy (503) sign-ins go to a separate `medibytes.security` log. Each event is one JSON line with: time, event, status, tenant, a keyed fingerprint of the typed name, the account id (failed logins on a real account only), whether the device is trusted, and the request id. Repeated throttled or busy events for one name are written at most once a minute, with a count of the repeats left out. A logging error never changes the sign-in answer. | `backend/app/services/security_events.py`, `backend/app/routes/auth.py` |
| 4. Password length | Passwords must have at least 15 characters, counted after NFKC. One policy function, `check_password_policy`, is used by every path that sets a password. The application has no admin reset or self-service change screen, so the only callers are `hash_password` and the `set_password` command. Existing shorter passwords keep working until they are changed. | `backend/app/services/auth.py`, `backend/app/set_password.py` |
| 5. Password handling | Passwords are NFKC-normalised before hashing and checking. A hash made before NFKC was applied, or with older Argon2 settings, is re-hashed at the next successful sign-in. If that re-hash fails, the old hash is kept and the sign-in still succeeds. An unknown user name costs as many hash checks as a known one. The Argon2id parameters (t=2, m=19456 KiB, p=1) are unchanged and pinned by a test. | `backend/app/services/auth.py` |
| 6. Cookies and HSTS | Checked by test in production mode with no code change. `mb_session`: HttpOnly, Secure, SameSite=Strict, path `/`, no Domain. `mb_device`: HttpOnly, Secure, SameSite=Strict, path `/api/auth/login`. HSTS: `max-age=31536000`. In development the cookie is not Secure and HSTS is not sent, as intended. | `backend/tests/test_phase1_auth_hardening.py` |

Documentation:
- `README.md` describes the settings table entry, sessions, passwords, browser cache and security events.
- `backend/.env.example` documents `SESSION_IDLE_SECONDS`.

## 3. Decisions taken

| Decision | Status |
|---|---|
| Idle limit 30 minutes | **Provisional.** Needs the clinical lead's approval. It can be changed with `SESSION_IDLE_SECONDS`. |
| Logout clears the browser cache only (`"cache"`, not `"storage"`) | Chosen with Neha. `"storage"` would also erase display settings (theme, sidebar, tour), and the app already removes the patient data itself. |
| Security events are kept apart from the clinical audit chain | Keeps the Phase 5 decision intact: the audit chain records successful sign-in, sign-out and password change only, never failed logins. Security events are kept for as long as the hosting platform keeps logs. |
| An idle session is ended by moving its `expires_at` forward to now, not by a revoke | `user_sessions.revoked_reason` has a CHECK constraint that allows only `logout`, `password_change` and `deactivated`. Reusing one of those would mislabel the event, and adding `idle` would need a migration. Moving `expires_at` forward needs no schema change. The application login already has UPDATE on the table, and the only constraint on that column (`expires_at > created_at`) always holds. **No migration was made.** |

## 4. Problems found and fixed during the final review

1. **An idle session could be revived (fixed).**
   - *Before:* an idle session was refused without any database change. Raising `SESSION_IDLE_SECONDS` later would have made those sessions valid again.
   - *Now:* the first idle refusal sets `expires_at = now`, which the existing expiry check treats as ended for good.
   - *Race handling:* the update applies only if `last_seen_at` has not changed since the row was read. Two requests arriving at the limit at the same moment therefore cannot end a session that one of them has just legitimately kept alive.
   - *Tests:* one test raises the limit tenfold and also winds the clock back; the session stays ended both times.
2. **The idle end crashed on the clinical schema (fixed).**
   - The first version wrote `revoked_reason = 'idle'`, which the CHECK constraint rejects.
   - This showed up as 7 failing idle tests on the clinical schema and is resolved by item 1.
3. **A long consultation recording could be lost (fixed).**
   - *Cause:* nobody touches the page while recording, so the session could go idle during a recording longer than 30 minutes. The upload then got a 401, the app signed out, and the recording was not kept for retry.
   - *Fix:* a recording in progress now counts as activity, and the 8-hour absolute limit still applies.
   - *Not tested automatically:* the frontend has no test runner, so this fix is covered only by the type check and the production build.

## 5. The five clinical-schema failures (they predate Phase 1)

All five fail the same way on a clean checkout of base commit `1a596f8`, which does not include the Phase 1 changes. That run used a detached worktree, so the working copy was not touched. In each case the test inserts or changes data in a way the clinical schema forbids. None of them shows a defect in discharge, bed-day or timeline behaviour, and none was modified.

CI runs only four smoke-test files against the clinical schema, not the full suite, so CI does not catch these.

| Test | Exact cause |
|---|---|
| `test_f09_discharge.py::test_superseded_and_unapproved_notes_are_not_quoted` | Inserts a timeline event with `status='draft'`. The clinical schema allows only `approved` and `superseded` (`timeline_events_status_check`). |
| `test_f09_discharge.py::test_missing_documentation_blocks_even_with_a_proper_reason` | Updates seeded event `evt_seed_procedure` to `status='retracted'`. The `timeline_events_write_once` trigger blocks any change except approved → superseded. |
| `test_f13_leakage.py::test_any_admitted_encounter_other_than_opd_still_has_bed_days[Daycare]` | Inserts encounter kind `Daycare`. The schema allows only `OPD`, `IPD`, `ICU`, `DAYCARE` and `ER`, in capitals (`encounters_kind_check`). |
| `test_f13_leakage.py::test_any_admitted_encounter_other_than_opd_still_has_bed_days[inpatient]` | Inserts encounter kind `inpatient`, which is 9 characters. The column is `varchar(8)`. |
| `test_f16_timeline.py::test_unapproved_and_rejected_events_never_appear` | Inserts a timeline event with `status='draft'` (as in the first row). |

Recommended follow-up, outside Phase 1: have these tests skip under `TEST_CLINICAL_SCHEMA=1`, or use values the clinical schema allows.

## 6. Test results (all actually run on 23 December 2026, after the final change)

Environment: Python 3.11.9 with the pinned `requirements.txt` versions (fastapi 0.163.2, starlette 1.3.1), and PostgreSQL 18 in Docker. CI uses Python 3.13.

| Suite | Result |
|---|---|
| New Phase 1 tests, SQLite | 34 passed |
| Full backend suite, SQLite | **1926 passed, 0 failed**, 60 skipped |
| Full backend suite, PostgreSQL plain schema | **1927 passed, 0 failed**, 59 skipped |
| CI clinical-schema smoke tests (CI's 4 files) | **68 passed, 0 failed**, 1 skipped |
| CI restricted application login job (CI's 14 files, run as `medibytes_app_demo` with row-level security) | **434 passed, 0 failed**, 5 skipped |
| New Phase 1 tests as the restricted application login | 34 passed |
| Full backend suite, PostgreSQL clinical schema | 1971 passed, **5 failed** (the pre-existing failures in section 5), 10 skipped |
| The same 5 tests on unchanged base `1a596f8`, clinical schema | 5 failed (confirms they predate Phase 1) |
| Frontend `tsc --noEmit` and `npm run build` | Succeeded (only the existing chunk-size warning) |
| Live development-server check (earlier in the session) | `no-store` on API responses; `Clear-Site-Data` on logout; session refused after logout; one security event line with no secrets; neither test password appeared in the server log |

Not run:
- The CI "Verify clinical schema and test-data coverage" step (`capture_plugin`, oracle and coverage scripts).
- GitHub Actions itself, because nothing was pushed.

## 7. Production verification still required

None of these checks was done: there was no access to the deployed host. After deployment, on the real HTTPS address:

1. Sign in and check the `mb_session` cookie: `HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/`, no `Domain`. Check `mb_device` the same way, with `Path=/api/auth/login`.
2. Check that `Strict-Transport-Security: max-age=31536000` reaches the browser, and that Railway or any proxy does not strip or change it.
3. Check that `/api/...` responses carry `Cache-Control: no-store` after any proxy or CDN, and that logout returns `Clear-Site-Data: "cache"`.
4. Leave a signed-in page untouched past the idle limit and confirm the next action goes to the sign-in page. Confirm that a page in active use stays signed in.
5. Confirm that `medibytes.security` lines reach the platform's log collector, and decide how long they are kept.
6. Confirm the production `SESSION_IDLE_SECONDS` value matches the approved one.

## 8. Known limitations

- **Idle accuracy:** the limit is accurate to about one minute (activity is written at most once a minute), and the page needs about one minute without input before it marks requests as background.
- **Recordings:** a recording left running keeps the session alive, up to the 8-hour absolute limit.
- **What counts as input:** reading a page without touching it for 30 minutes ends the session, by design. Input in another browser tab of the same app counts only for that tab.
- **Security log retention and alerting:** retention depends on the hosting platform. Nothing alerts on these events yet.
- **Short passwords:** existing passwords shorter than 15 characters stay valid until changed. There is no forced reset.
- **Re-hash failures:** a failed hash upgrade writes only a warning, and is tried again at the next sign-in.
- **CI coverage gap:** the new Phase 1 tests run in CI's SQLite and PostgreSQL jobs, but not in the restricted-login job (they pass there locally). Adding `tests/test_phase1_auth_hardening.py` to that job's list is recommended.

## 9. Still needs approval

1. The clinical lead approves the 30-minute idle limit, or chooses another value.
2. The lead approves that a recording in progress counts as activity.
3. Production verification (section 7) after deployment.
4. A decision on retention and alerting for security events.
5. Permission to commit and push: given; committed and pushed as `a7d7849`.
