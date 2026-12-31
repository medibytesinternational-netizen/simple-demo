# MediBytes – OWASP ASVS 5.0 Reassessment (version 2)

| | |
|---|---|
| Project | MediBytes clinical application (`medibytesinternational-netizen/simple-demo`) |
| Standard | OWASP ASVS 5.0.0 (May 2025): V6 Authentication (47 requirements), V8 Authorization (13) |
| Date | 31 December 2026 |
| Code inspected | Branch `feat/audit-improvements` at commit `37aa2c71dece255957e4dd4c06c662ba4a4404d2`, **plus uncommitted local changes** (Section 3). Nothing is committed or pushed. |
| Source of truth | `ASVS_5_Final_Assessment/MediBytes_ASVS_5_Authentication_and_Authorization_Assessment.md` (30 Dec 2026). That report and all earlier reports are unchanged. |
| Related | `ASVS_5_Remediation_Progress/` (30 Dec work and its independent-review fixes); `MediBytes_ASVS_5_Decision_Register.md` (this folder) |
| Prepared for | MediBytes technical lead, security reviewer and management |

**What this is.** A requirement-by-requirement re-check of all 60 requirements against the current code and tests, after the 30 December remediation and the 31 December completion work. A requirement counts as implemented only where code enforces it and a test exercises it. Documentation requirements (V8.1.x) count only where the document matches the code, and a test checks that where possible.

**What this is not.** It is not an ASVS compliance claim and not a production security sign-off. No production or cloud environment was inspected.

---

## 1. Summary

| Status | V6 | V8 | Total | 30 Dec assessment |
|---|---|---|---|---|
| Implemented (code and tests) | 28 | 8 | **36** | 28 |
| Partly implemented | 9 | 5 | **14** | 20 |
| Missing | 0 | 0 | **0** | 2 |
| Not applicable | 10 | 0 | **10** | 10 |
| **Total** | **47** | **13** | **60** | 60 |

Of the 36 implemented, **3 cannot work in production until something external is supplied or confirmed**:

- V6.2.4 and V6.2.12: production refuses to start without an approved password list, and none exists yet.
- V6.3.4: depends on the deployed `LOCAL_DEMO_LOGIN` setting being off, which start-up enforces but nobody has seen on the host.

Several others carry a production-evidence note (Section 6).

**Moved since 30 December:**

- To Implemented: V6.2.4, V6.2.12, V6.4.1, V6.4.6 (production enforcement in code); V8.1.1, V8.1.3, V8.1.4 (tracked authorization document, matrix tested against code); V8.3.3 (system subjects documented; per-user rules in the application tier).
- Missing → Implemented: V8.1.3, V8.1.4.
- Still Partly: V8.2.2 (patient-level access, AZ-01) and 13 others, each waiting on a named decision (Decision Register).

**Most important remaining gap.** Any signed-in staff member can still open any patient's record (V8.2.2, AZ-01). Care-team enforcement is not built, because the clinical decisions (D-AZ-01..04) and an authoritative assignment source do not exist. No assignments or clinical policy were invented.

---

## 2. Requirement-by-requirement status

Paths: `auth.py` = `backend/app/services/auth.py`; `routes/auth.py` = `backend/app/routes/auth.py`; `config.py` = `backend/app/config.py`; tests are in `backend/tests/`. "Next" says whether the remaining work is code that can be done now, an external decision (D-…, see the Decision Register) or production evidence.

### V6.1 Authentication documentation

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V6.1.1 | Documented anti-automation and lockout-abuse protection | Implemented | `README.md` sign-in throttling; `login_limits.py` docstring and code (per-name and per-device counters, no per-IP lock) | `test_phase2_auth.py::test_an_account_cools_down_after_repeated_failures_even_for_the_right_password` | Limit values PROVISIONAL (D-TL-07). Edge/WAF rules: production evidence |
| V6.1.2 | Documented list of banned context words | Partly | Product name and own name/id built in (`auth.py`); `PASSWORD_CONTEXT_WORDS` empty by default; production start-up now **warns** while it is empty | `test_asvs_v6_remediation.py::test_the_hospitals_configured_words_are_refused` | Hospital word list (D-H-01) |
| V6.1.3 | Every authentication pathway documented | Implemented | `README.md` "Sign-in pathways"; matches `routes/auth.py` and `main.py` | Route guard tests (`test_route_authorization.py::test_every_route_has_a_declared_authorization`) | — |

### V6.2 Password security

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V6.2.1 | Minimum length 8 (15 recommended) | Implemented | `MIN_PASSWORD_LENGTH = 15` (`auth.py:57`) | `test_phase1_auth_hardening.py::test_a_password_needs_fifteen_characters` | — |
| V6.2.2 | Users can change their password | Implemented | `routes/auth.py` `change_password`; UI `AccountSecurity.tsx` | Phase 2 suites | — |
| V6.2.3 | Change needs current and new password | Implemented | `PasswordChange` model (now also refuses unknown fields) | `test_phase2_mfa_and_accounts.py::test_guessing_the_current_password_from_an_open_session_is_throttled` | — |
| V6.2.4 | Checked against the top 3,000+ common passwords | Implemented in code; **blocked for production by the missing list** | Production refuses to start unless `BREACHED_PASSWORDS_MODE=enforce` and the list is readable, well formed, strictly sorted with no repeats, at least 3,000 entries (first and last 3,000 lines checked) (`config.password_list_problems`, `breached_passwords.list_problem`). Operator commands refuse on the same terms (`operator_refusal`). An unreadable list refuses the password | `test_asvs5_remediation.py`: `test_production_refuses_a_missing_list_or_a_mode_that_only_logs`, `test_a_short_malformed_unsorted_or_unreadable_list_is_refused`, `test_a_list_padded_with_one_repeated_entry_is_refused`, `test_a_fault_near_the_end_of_a_long_list_is_refused`, `test_a_listed_password_is_refused_in_enforce_mode_and_an_unlisted_one_is_accepted`, `test_the_operator_commands_refuse_production_without_the_password_list` | Approved, licensed list (D-L-01). Middle of the file not checked at start-up (Section 6) |
| V6.2.5 | No composition rules | Implemented | `check_password_policy` checks length, context words and the list only | Phase 1 suites | — |
| V6.2.6 | Password fields masked | Implemented | `type="password"` in `SignIn.tsx`, `AccountSecurity.tsx`; `getpass` on the command line | UI review (no automated UI test) | — |
| V6.2.7 | Paste and password managers allowed | Implemented | No paste blocking; `autoComplete` `current-password`/`new-password`; no `maxLength` on password fields | Code review | — |
| V6.2.8 | Verified exactly as typed | Partly | No truncation (Argon2id, 1,024 characters), but NFKC normalisation (`auth.py:67`) | — | Accept as deviation or migrate (D-TL-01). Not changed: removing it would lock out people whose passwords NFKC changes |
| V6.2.9 | 64+ characters allowed | Implemented | `MAX_PASSWORD_LENGTH = 1024` | `test_phase2_auth.py::test_a_password_at_the_length_limit_still_signs_in` | — |
| V6.2.10 | No forced periodic change | Implemented | No password age or expiry anywhere | Code review | — |
| V6.2.11 | Context-word list used | Partly | `relies_on_context_words` applied at every password set | `test_asvs_v6_remediation.py::test_passwords_made_of_context_words_are_refused` | Hospital list (D-H-01) |
| V6.2.12 | Checked against breached passwords | Implemented in code; **blocked for production by the missing list** | Same mechanism and production refusal as V6.2.4 | As V6.2.4 | D-L-01 |

### V6.3 General authentication security

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V6.3.1 | Brute-force controls as documented | Implemented | `login_limits.py`: atomic counting, progressive cooldown, concurrency cap; at sign-in, second step, passkey, reset | `test_phase2_auth.py::test_trusted_browsers_keep_their_own_check_slots_when_unknown_browsers_flood` | Edge/WAF: production evidence (P-05) |
| V6.3.2 | No default accounts, or disabled | Partly | No default passwords; a passwordless account cannot sign in. Demo starter staff (incl. Admin) still seeded active on PostgreSQL, production included | `test_phase2_auth.py::test_staff_with_no_password_set_cannot_sign_in` | No staff-provisioning command exists; leaving starters out would lock everyone out. Onboarding decision and a provisioning command (D-TL-05) |
| V6.3.3 | MFA required | Partly | Production refuses MFA off, missing roles, a missing or past deadline, or a log period over 14 days; log becomes enforce after the deadline | `test_p4s5_mfa_notices_rollout.py::test_production_refuses_each_unsafe_setting`, `::test_the_effective_mode_turns_to_enforce_the_day_after_the_deadline` | Password-only sign-in possible during the approved ≤14-day log stage. Start production in enforce or keep the log stage (D-TL-06); confirm deployed values (P-01) |
| V6.3.4 | No undocumented pathways | Implemented in code; production evidence | Production now refuses to start with `LOCAL_DEMO_LOGIN` on; demo sign-in confined to development, local database and loopback; `X-User-Id` only in test mode | `test_asvs5_remediation.py::test_production_refuses_the_local_demo_sign_in`; `test_local_demo_login.py` (27 tests) | Confirm on the host (P-02) |
| V6.3.5 | Users told of suspicious sign-in attempts | Partly | Notices for failed attempts on a real account, for a right password with a wrong second step, and (new) for a sign-in after 3+ failed sign-in attempts in the throttle's current run, on every sign-in path, one per run, never failing the sign-in (`user_notices.after_failures`, `login_limits.recent_failures`) | `test_asvs5_remediation.py`: `test_a_sign_in_after_three_failed_attempts_tells_the_owner_once`, `test_a_remembered_browser_is_told_once_per_run_and_of_later_failures`, `test_a_sign_in_finished_with_an_authenticator_code_is_reported`, `test_a_notice_that_cannot_be_written_or_counted_never_fails_the_sign_in`; `test_phase3_passkeys.py::test_a_sign_in_finished_with_a_passkey_after_failed_attempts_is_reported` | Unusual location/device cannot be detected: no IP or device data by approved decision. Wording and threshold PROVISIONAL (D-H-02) |
| V6.3.6 | E-mail not an authentication factor | Implemented | No e-mail reset or code; in-person reset codes | Code review | — |
| V6.3.7 | Told after credential changes | Implemented | `CREDENTIAL_CHANGES`, written with the audit entry, so operator commands are covered | `test_asvs_v6_remediation.py::test_every_credential_change_tells_its_owner_and_who_did_it` | Wording PROVISIONAL (D-H-02) |
| V6.3.8 | No username enumeration | Implemented | One message for every failure; dummy hash for unknown names; one reset answer | `test_phase2_auth.py::test_a_wrong_password_or_unknown_name_is_refused_with_one_message`, `test_phase1_auth_hardening.py::test_an_unknown_name_costs_as_many_checks_as_a_known_one` | Timing on a production-like host (P-06) |

### V6.4 Factor lifecycle and recovery

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V6.4.1 | System-issued initial secrets random, expiring, not long-term | Implemented | Reset codes 256-bit, 15 min, single use, hash only. In production `set_password` sets only the first Admin's password while nobody has one (`set_password.bootstrap_refusal`); everyone else gets a reset code | `test_asvs5_remediation.py::test_in_production_the_operator_cannot_choose_a_staff_members_password`; `test_asvs_v6_remediation.py::test_bootstrap_only_mode_allows_only_the_admin_when_nobody_has_a_password` | — |
| V6.4.2 | No hints or secret questions | Implemented | No such field anywhere | Code review | — |
| V6.4.3 | Reset does not bypass MFA | Implemented | Reset sets the password only, starts no session; a reset needs an enrolled factor | `test_reset_code_takeover.py::test_an_enrolled_person_gets_a_code_and_is_still_asked_for_the_second_factor` | Depends on MFA in production (P-01) |
| V6.4.4 | Lost-factor recovery as strong as enrolment | Partly | In production an authenticator reset (Admin or operator) is refused without an identity-check note of 10–300 characters; audited | `test_asvs5_remediation.py::test_in_production_an_authenticator_reset_needs_the_identity_check` | Free text until the hospital approves a proofing procedure (D-H-03) |
| V6.4.5 | Renewal reminders | Not applicable | No expiring long-lived credentials | — | — |
| V6.4.6 | Admin starts a reset but cannot choose the password | Implemented | In-app Admin issues a code only; operator `set_password` bootstrap-only in production | As V6.4.1; `test_asvs_v6_remediation.py::test_the_operator_issues_a_reset_code_and_never_learns_the_password` | — |

### V6.5 Multi-factor authentication

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V6.5.1 | Codes single use | Implemented | Conditional update on TOTP step; backup codes marked used atomically | `test_phase2_mfa_and_accounts.py::test_a_code_is_never_accepted_twice`, `::test_a_backup_code_works_once` | — |
| V6.5.2 | Backup codes < 112 bits use a salted hash | Partly | New codes 120 bits; legacy 80-bit codes accepted (unsalted SHA-256) while `LEGACY_BACKUP_CODES_ACCEPTED=1` (default); production warns | `test_asvs_v6_remediation.py::test_older_backup_codes_can_be_refused_while_new_ones_still_work` | When to turn legacy codes off, after staff regenerate (D-TL-02) |
| V6.5.3 | Secure random generation | Implemented | `secrets` throughout | Code review | — |
| V6.5.4 | ≥ 20 bits of entropy | Implemented | 120-bit backup codes, 256-bit reset codes | `test_asvs_v6_remediation.py::test_new_backup_codes_carry_at_least_112_bits_and_work_once` | — |
| V6.5.5 | TOTP valid ≤ 30 s | Partly | 30-s step; previous step accepted while `TOTP_ACCEPT_PREVIOUS_STEP=1` (approved roadmap default); production warns | `test_asvs_v6_remediation.py::test_the_previous_step_can_be_switched_off` | Reopen the approved window or keep it (D-TL-03) |
| V6.5.6 | Lost factors revocable | Implemented | Own passkey removal; new backup codes retire old; Admin/operator reset clears all and ends sessions | `test_phase3_passkeys.py::test_removing_ones_own_passkey`; `test_phase2_mfa_and_accounts.py::test_an_admin_reset_clears_the_authenticator_and_ends_every_session` | — |
| V6.5.7 | Biometrics second factor only | Implemented | Passkey only completes a pending password step | `test_phase3_passkeys.py::test_a_passkey_alone_never_signs_in` | — |
| V6.5.8 | TOTP on server time | Implemented | `mfa._epoch = time.time`; client sends the code only | Code review | Server clock sync (P-07) |

### V6.6 Out-of-band, V6.7 Cryptographic, V6.8 Identity provider

| ID | Status | Reason / evidence |
|---|---|---|
| V6.6.1, V6.6.2, V6.6.3, V6.6.4 | Not applicable | No SMS, phone, e-mail or push authenticators. Reset codes are in-person recovery (V6.4) and are throttled separately |
| V6.7.1 | Not applicable | Passkey attestation "none": no certificates. Trust settings from configuration only; `test_phase3_passkeys.py::test_the_rp_id_and_origin_never_come_from_the_request` |
| V6.7.2 | Implemented | 256-bit, single-use, 5-minute, purpose-bound challenges; `test_phase3_passkeys.py::test_a_sign_in_challenge_cannot_be_replayed` |
| V6.8.1, V6.8.2, V6.8.3, V6.8.4 | Not applicable | Local sign-in only; no SAML, OIDC, OAuth or JWT. Reassess if hospital single sign-on is added |

### V8 Authorization

| ID | Expects | Status | Implementation | Tests | Missing / next |
|---|---|---|---|---|---|
| V8.1.1 | Documented function- and data-level rules | Implemented | Tracked `docs/security/Authorization_Rules.md`: role × action matrix generated from `PERMISSIONS`, patient-access rule (AZ-01 stated as not built) | `test_authorization_rules_doc.py::test_the_documented_matrix_is_exactly_the_permission_table`, `::test_the_document_states_that_care_team_enforcement_is_not_built` | — |
| V8.1.2 | Documented field-level rules | Partly | Field matrix per resource and role in the same document | Billing field removal tested in existing suites | Admin clinical access undecided (D-AZ-04) |
| V8.1.3 | Documented contextual attributes | Implemented | Section 4 of the document: session age, idle, re-auth recency, failures, break-glass window, MFA log period; IP, device, location deliberately not collected | Values checked against `config.py` and `auth.py` in this review | — |
| V8.1.4 | Documented thresholds and actions | Implemented (values provisional) | Factor / threshold / action / owner table; corrected on 31 Dec for the sign-in notice | As V8.1.3 | Values marked PROVISIONAL await approval (D-TL-07, D-CL-02) |
| V8.2.1 | Function-level access | Implemented | `require(action)` fails closed and records refusals | `test_route_authorization.py::test_every_route_has_a_declared_authorization`, `::test_nobody_signed_in_is_refused_on_every_other_route`; `test_phase6_role_route_matrix.py::test_a_role_without_the_action_is_refused_before_the_handler` | — |
| V8.2.2 | Record-level access (IDOR/BOLA) | **Partly** | Records bound to the open patient (404 otherwise), tenant keys, own-event checks. **Any signed-in staff member can open any patient**; care-team check is log-only and off; patient list shows everyone | `test_phase3_patient_access.py::test_another_patients_record_is_not_found_and_nothing_changes` | **AZ-01: D-AZ-01..04, D-AZ-01a/b and an authoritative assignment source.** Not built: building it would mean choosing clinical policy |
| V8.2.3 | Field-level access (BOPLA) | Partly | Billing fields removed server-side for roles without `revenue_work`; actor fields only from the session; **unknown fields now refused on 15 request models** (12 sign-in, account identity check, break-glass, Admin credit pack) | `test_asvs5_remediation.py::test_sign_in_and_account_requests_refuse_unexpected_fields`, `::test_break_glass_and_credit_pack_requests_refuse_unexpected_fields`; `test_role_access_security.py::test_names_sent_in_a_request_body_are_ignored_on_every_draft_and_consent_write` | Clinical request models still accept unknown fields: every client payload must be audited first (D-TL-08). No per-role field rules beyond billing (D-AZ-04) |
| V8.2.4 | Adaptive controls | Partly | Idle 30 min and absolute 8 h (PROVISIONAL); password re-entry for high-risk actions; clinical-signing re-auth built, off | `test_az10_daz14_assignment_and_reauth.py::test_when_on_a_medicine_order_needs_a_recent_password` | D-AZ-14 (switch on?), idle approval (D-CL-02). No device/location by decision |
| V8.3.1 | Enforced on the server | Implemented | Frontend only mirrors `allowed_actions` from the server | Every API test bypasses the UI | — |
| V8.3.2 | Changes take effect immediately | Implemented | Role re-read per request in clinical mode; deactivation ends sessions | `test_phase3_sessions.py::test_a_role_changed_directly_in_sql_still_ends_sessions_at_the_next_request`; `test_phase2_auth.py::test_deactivating_a_user_ends_their_sessions_at_once_and_for_good` | A role change made directly in SQL is not audited |
| V8.3.3 | Originating subject's permissions | Implemented (application tier) | Actor always from the session; system link `sys_hms` limited to two routes; background workers documented as fixed-scope system subjects (document Section 5) | `test_route_authorization.py` system-route tests | The database login cannot tell users apart (row-level security separates hospitals); per-user rules are in the application tier by design |
| V8.4.1 | Cross-tenant controls | Implemented | Forced row-level security on every tenant table; tenant set per transaction; production refuses a login that bypasses it | `test_phase4_rls.py`, `test_az02_two_hospitals.py` (restricted-login runs) | Production login and schema (P-03) |
| V8.4.2 | Admin functions protected in layers | Partly | High-risk Admin actions need a password within 5 min; recovery separation; MFA required in production | `test_phase2_mfa_and_accounts.py` re-auth tests | Other Admin pages (audit, insights, registration) need only the session: step-up scope (D-TL-04) |

---

## 3. Fixes completed (30 and 31 December, all uncommitted)

**30 December (ASVS remediation; details in `ASVS_5_Remediation_Progress`).** Production password-list refusal; demo sign-in refused in production; operator `set_password` bootstrap-only in production; identity check required for authenticator reset in production; sign-in-after-failures notice (migration 0024); strict fields on sign-in and account models; tracked authorization document with a test; start-up warnings for context words, legacy backup codes and the TOTP window.

**Independent-review corrections (30–31 December).**

1. Operator commands now refuse production without the approved list.
2. Sign-in notice: count from the throttle, all sign-in paths, one per run, never fails a sign-in.
3. Migration 0024 downgrade works under forced row-level security with notices present.
4. Password-list check refuses repeats and checks the end of the file.

**31 December completion work.**

| Change | Why | Evidence |
|---|---|---|
| Demo clock never runs backwards (`backend/app/clock.py`); a demo reset may still restart it | The Docker VM stepped its wall clock back ~0.1 s every ~30 s. A message queued a moment earlier then looked not yet due (failure in `test_s17_integration.py`). Production uses the real clock and is unchanged (Section 6) | `test_demo_clock_monotonic.py` (2 tests); the 2-second step reproduction now passes |
| Storage tests damage objects for certain (`test_phase7_storage.py`, 2 places) | Writing `0x00` over the last byte changed nothing when the random AES-GCM tag already ended in `0x00` (1 run in 256), so the server rightly returned the file and the test failed. A test defect, not an application defect | Reproduced: forcing a tag ending in `0x00` gave `assert 200 == 500` at line 307. Passes after the fix |
| Strict fields on the break-glass declaration and the Admin credit-pack purchase | ASVS 8.2.3. Break-glass has no frontend caller; the Credits page sends only `{ size }` | `test_asvs5_remediation.py::test_break_glass_and_credit_pack_requests_refuse_unexpected_fields` |
| `docs/security/Authorization_Rules.md`: sign-in notice row and request-field paragraph corrected | It still described "3 or more in 15 minutes" and no strict request models | Matches `user_notices`, `login_limits` and the models |
| Fixes from the independent review (L1, L3, L4, I1, I3; wording L2, L5) | Section 5 | 3 new tests in `test_asvs5_remediation.py`; two fail when their fix is removed (checked) |
| Progress report: three approved corrections | Clock-step evidence; suppressed runs still visible; accurate cookie description | `ASVS_5_Remediation_Progress.md` / `.pdf` |

**Deliberately not changed (would need a decision):** care-team enforcement, demo-starter seeding, NFKC, legacy backup codes, TOTP window, Admin step-up scope, clinical-signing re-auth, strict fields on clinical requests, migration 0022.

---

## 4. Test evidence

All results below were produced on 31 December 2026 against the final working tree, including every fix in Section 5. Nothing was skipped or weakened to pass.

**Environment.** Full replay of the CI workflow in Docker on the developer machine (Windows 11, Docker VM with 7.58 GiB RAM, 2 GiB swap, 12 CPUs): `python:3.13` for the backend, `postgres:18`, `node:20` for the frontend. Focused runs on Windows with Python 3.11 and SQLite. A clock monitor ran alongside the replay.

| Step | Command (as in `.github/workflows`) | Result |
|---|---|---|
| Frontend | `npm ci`; `npx tsc --noEmit`; `npm run build` | exit 0, exit 0, exit 0 |
| 1 SQLite full suite | `pytest` | **2,802 passed, 93 skipped, 0 failed** (7 min 46 s) |
| 2 PostgreSQL 18 plain | `pytest` against PostgreSQL | **2,813 passed, 82 skipped, 0 failed** (12 min 38 s) |
| 3 Clinical schema | `CLINICAL_PG_SCHEMA=1 pytest` (smoke set) | **425 passed, 3 skipped, 0 failed** |
| 4 Clinical schema, restricted login (row-level security enforced) | as 3, application login without BYPASSRLS | **791 passed, 8 skipped, 0 failed** |
| 5 Coverage projection | `project.py --capture` | **Not completed: killed by the kernel (exit 137)** after a 1.94 GB capture; memory limit of this machine (Section 6). Passed in GitHub Actions run 52752411147 on the earlier code |
| 6 Migration round trip | fresh database: `alembic upgrade head`, `downgrade base`, `upgrade head` | **OK**, head `0024_notice_after_failures` |
| Focused (Windows, SQLite) | 11 auth, notice, MFA, passkey, storage, s17 and start-up suites | **334 passed, 24 skipped, 0 failed** |
| Whitespace | `git diff --check` | clean |

The 0024 downgrade under a migration login that cannot bypass row-level security is covered by `test_migration_0024_steps_down_and_up_with_such_a_notice_under_an_owner_login_without_bypassrls`, which ran in steps 2–4.

**Failures found and resolved (31 December).**

| Failure | Cause (evidence) | Resolution |
|---|---|---|
| `test_s17_integration.py`: queued message not requeued (`assert 0 == 1`), PostgreSQL run 2 of 30 Dec | Docker VM wall clock stepped **back** 0.08–0.10 s about every 30 s (43 steps logged, none forward). Reproduced every time with a plugin that steps the clock back 2 s | Monotonic demo clock. The reproduction now passes. In the final replay the clock stepped back **58 times (0.079–0.100 s)** and every PostgreSQL step passed |
| `test_phase7_storage.py` line 307: `assert 200 == 500`, PostgreSQL run 1 of 30 Dec | Test defect: writing `0x00` over the last byte does nothing when the random AES-GCM tag already ends in `0x00` (1 in 256). Reproduced every time by forcing such a tag. The clock was ruled out: 10 runs with random jitter and stepping back 2 s after every request still passed | The test now flips a bit, so the object is always damaged. 4 passed with the forced tag |
| Coverage step 5 killed | Kernel log: `project.py` killed at 7.07–7.20 GB resident memory, 4 times; this VM has 7.58 GiB in total, shared with PostgreSQL | Not resolved locally (no WSL memory change made). Environment limit; it ran in CI before |
| New test `test_a_new_run_after_...` failed first with 429 | Test defect: 5 failures reach the sign-in lock | Uses 4 failures, still below the lock |

Neither failure is called flaky: both have a confirmed cause and a deterministic reproduction.

---

## 5. Independent security review

A separate reviewer (fresh context, read-only, no tests run) traced the full uncommitted diff: sign-in paths, throttle, notices, password list, clock, operator commands, migration 0024, the frontend payloads against the strict models, and the tests.

**Result: no High or Medium findings.** Nothing lets a sign-in succeed that should fail, skips a second factor or crosses hospitals. Every frontend request body matches its strict model.

| # | Finding | Severity | Outcome |
|---|---|---|---|
| L1 | Password-list end-of-file check skipped when the last line is longer than the checked window (a valid list never has one); a file without newlines was read whole into memory | Low | **Fixed.** Lines over 64 bytes are refused; a short end window is refused; lines are read with a length bound. `test_a_very_long_last_line_cannot_hide_the_end_of_the_list` (fails without the fix) |
| L2 | The sign-in notice count includes wrong second steps and unfinished right passwords, not only wrong passwords | Low | **Fixed in wording.** Code comments and `Authorization_Rules.md` now say "failed sign-in attempts" and list what is counted. The notice text already said "failed attempt(s)" |
| L3 | After a sign-in from an unremembered browser (which ends the run), a new smaller run within 30 minutes was not reported | Low | **Fixed.** The 30-minute repeat rule now applies only after a remembered browser's sign-in. `test_a_new_run_after_a_sign_in_from_an_unremembered_browser_is_reported_again` (fails without the fix). Remaining corner: a run reported at a remembered browser and then finished at another browser can be reported twice |
| L4 | Demo clock: a reset racing a clock read could be undone (demo and tests only) | Low | **Fixed.** The time is computed inside the lock |
| L5 | `Authorization_Rules.md` still said no request model refuses unknown fields | Low | **Fixed.** Names the routes that refuse and says all others, clinical included, still drop |
| I1 | Production with an unreadable list reported the same problem twice | Info | **Fixed.** `test_production_names_an_unreadable_list_once` |
| I2 | The failed-attempt count is readable in the signed session cookie at the second step | Info | **Accepted, documented** (Section 6). Moving it server-side is a design change |
| I3 | The notice error path could still raise if the rollback itself failed | Info | **Fixed.** The rollback is guarded; the sign-in still goes ahead |
| I4 | Huge first line read into memory at start-up | Info | **Fixed** with L1 |
| P1 | Possible: failed guesses from a stolen remembered-browser cookie are not in the sign-in notice | Possible | **Checked: covered elsewhere.** Every failed attempt on a real account raises the failed-attempts notice (`security_events.record`), whichever browser |
| P2 | Possible: Admin reset form may not mark the identity-check note as required in production | Possible | **Not changed.** The server refuses with a clear message; the label is a UI improvement, pending the proofing procedure (D-H-03) |

---

## 6. Known limitations and remaining risks

- **Patient-level access (V8.2.2).** Any signed-in staff member can open any patient. This is the largest remaining risk. It needs D-AZ-01..04 and an assignment source.
- **Production cannot start without a licensed password list.** This is deliberate (fail closed). It must not be relaxed quietly.
- **Password-list middle not checked at start-up.** The first and last 3,000 lines are checked. A full scan costs minutes per billion lines in every process at every start. Lists built with `python -m app.build_password_list` are checked in full when built.
- **Sign-in notice limits.** The count is of failed sign-in attempts (wrong passwords, wrong second steps, right passwords whose second step was not finished), not only wrong passwords. After a remembered browser's sign-in, a run no larger than a report from the last 30 minutes is not reported again; its failures still show in the separate failed-attempts notice. A run reported at a remembered browser and then finished at another browser can be reported twice. Two sign-ins at the same instant can both report.
- **Session cookie.** At the second step the failed-attempt count travels in the signed (not encrypted) session cookie. Someone with the password but not the second factor can read the count. It cannot be altered or usefully replayed.
- **Real clock in production can also step back slightly.** The effect found here is benign in production: a message's delivery slips to the next delivery cycle (every 60 s). The demo-clock guard does not apply to the real clock.
- **Migration 0022 downgrade** has the same forced-row-level-security problem 0024 had (Section 7). Not changed.
- **Coverage step not completed locally.** The projection (`docs/postgresql/clinical-db/tools/project.py --capture`) was killed by the kernel at 7.0–7.2 GB resident memory, four times (kernel log). The local Docker VM has 7.58 GiB RAM and 2 GiB swap, shared with PostgreSQL. GitHub Actions run 52752411147 passed this step. This is an environment limit, but the tool's 7 GB+ footprint is itself a CI risk if runner memory shrinks.
- **Demo starter accounts** remain in production databases (V6.3.2).
- **No production verification** of any setting (Section 8).

---

## 7. Migration 0022: risks and a separate plan (not implemented)

**Problem.** `0022_break_glass_frequency` downgrade deletes counter rows of two rules, then restores the older check. `security_alert_counters` has `FORCE ROW LEVEL SECURITY` (`0017_security_alerts.sql:19-20`). Under a migration login that owns the table but cannot bypass row-level security (production), the delete sees no rows. If any such row exists, restoring the check fails and the downgrade rolls back. This is the same pattern confirmed for 0024.

**Risk today.** Low. The downgrade fails safely: nothing is half-applied and no data is lost. Rows of those rules exist only if the break-glass frequency alert has counted declarations. A downgrade below 0022 is not part of any planned operation.

**Options.**

1. Edit only 0022's `downgrade()` to lift `FORCE ROW LEVEL SECURITY` for the delete and restore it in the same transaction, exactly as 0024. Upgrade, schema and history are unchanged. Add a regression test like `test_migration_0024_steps_down_and_up_with_such_a_notice_under_an_owner_login_without_bypassrls`. **Recommended.**
2. Leave 0022 as is and document that a downgrade below 0022 first needs those rows deleted by a login that bypasses row-level security, with a backup taken first.

**Needs:** technical-lead approval (D-TL-09) before any change.

---

## 8. Production verification checklist (none of this has been done)

| # | Check | Who |
|---|---|---|
| P-01 | `MEDIBYTES_ENV=production`; `MFA_MODE` enforce (or log with a deadline ≤ 14 days) for all four roles; valid `MFA_ENCRYPTION_KEY` | Production administrator |
| P-02 | `LOCAL_DEMO_LOGIN` unset or 0; `USER_NOTICES=on` after wording approval | Production administrator |
| P-03 | Restricted application login (not superuser, no BYPASSRLS, no DELETE); `CLINICAL_PG_SCHEMA=1`; migration head `0024_notice_after_failures`; separate `MIGRATION_DATABASE_URL` | Production administrator |
| P-04 | `BREACHED_PASSWORDS_FILE` names the approved list built with `build_password_list`; `BREACHED_PASSWORDS_MODE=enforce` | Production administrator, with the licensed list |
| P-05 | Edge/WAF rate limits for sign-in, second step and reset | Production administrator |
| P-06 | Sign-in timing for known vs unknown names on a production-like host (`backend/tools/measure_auth_timing.py`) | Technical lead |
| P-07 | Server clock synchronised (TOTP, session ages) | Production administrator |
| P-08 | `WEBAUTHN_RP_ID` and origins, if passkeys are enabled (hostname still unconfirmed) | Production administrator |
| P-09 | `PASSWORD_CONTEXT_WORDS` set from the hospital list | Production administrator |
| P-10 | Only real staff accounts active; demo starters handled per D-TL-05 | Technical lead, hospital |

---

## 9. Sign-off statement

**Security sign-off is not justified.**

- Patient-level access (V8.2.2, AZ-01) is not enforced and has no signed risk acceptance.
- 14 requirements are partly implemented, each waiting on a named decision (Decision Register).
- No approved password list exists, so production cannot yet start.
- No production setting has been verified.

The code-level work that could be done safely without those decisions is complete and tested (Section 4). This report does not claim ASVS compliance at any level.
