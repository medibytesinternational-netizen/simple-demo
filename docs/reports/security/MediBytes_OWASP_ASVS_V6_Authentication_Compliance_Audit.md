# MediBytes: OWASP ASVS 5.0.0 V6 Authentication Compliance Audit

| | |
|---|---|
| Date | 24 December 2026 |
| Code assessed | `feat/audit-improvements` at `4586498` (PR #17; Phases 1–4 committed) |
| Standard | OWASP ASVS 5.0.0, chapter V6 Authentication (47 requirements, 6.1.1–6.8.4) |
| Type | Assessment only. No application code, configuration or existing report was changed. |
| Environment | Local code inspection and local tests only. **No production or hosted system was contacted.** Nothing here is production-verified. |
| Update | 25 December 2026: three remediation batches, uncommitted. Sections A–G keep the original 24 December results; sections H, I and J record the batches. Current statuses: section I.3, confirmed unchanged in J. |

## Evidence used

- **Code:**
  - `backend/app/services/auth.py`, `mfa.py`, `passkeys.py`, `password_reset.py`, `breached_passwords.py`, `login_limits.py`, `security_events.py`, `security_alerts.py`, `password_pepper.py`;
  - `backend/app/routes/auth.py`, `accounts.py`;
  - `backend/app/local_demo.py`, `set_password.py`, `reset_mfa.py`, `config.py`;
  - `frontend/src/components/SignIn.tsx`, `AccountSecurity.tsx`.
- **Existing tests:**
  - `tests/test_phase1_auth_hardening.py`, `test_phase1_security.py`, `test_phase2_auth.py`;
  - `tests/test_phase2_mfa_and_accounts.py`, `test_phase3_sessions.py`, `test_phase3_passkeys.py`;
  - `tests/test_phase4_security_alerts.py`, `test_phase4_password_pepper.py`.
- **CI:** PR #17 run 51528479484 at `4586498`. All jobs passed: SQLite, PostgreSQL, the clinical schema as the restricted login, and the schema/coverage verification.
- **Audit probes written and run for this audit**, kept in a scratch folder outside the repository and not committed. **4 passed**:
  1. `6.4.3`: a password reset code does not bypass an enrolled authenticator. The next sign-in still answers `{"mfa": "verify"}`.
  2. `6.2.5/6.2.9`: passwords of any composition (spaces, accents, emoji), 64 characters and 1024 characters can be set and used.
  3. `6.2.8`: lower-case, upper-case, truncated or extended variants are refused. A 1025-character password is refused, never truncated.
- **Default configuration** as shipped (`config.py`, `.env.example`, `README.md`). The production configuration is not known to this audit.

---

## A. Executive summary

| Status | Count |
|---|---|
| PASS | 21 |
| PARTIAL | 11 |
| FAIL | 5 |
| NOT VERIFIED | 0 |
| NOT APPLICABLE | 10 |
| **Total** | **47** |

By level (each requirement counted once, at its own level):

| Level | Requirements | PASS | PARTIAL | FAIL | N/A |
|---|---|---|---|---|---|
| L1 | 13 | 10 | 3 (6.2.4, 6.2.8, 6.4.1) | 0 | 0 |
| L2 | 22 | 6 | 6 | 3 (6.1.2, 6.2.11, 6.5.2) | 7 (out-of-band, IdP) |
| L3 | 12 | 5 | 2 | 2 (6.3.5, 6.3.7) | 3 |
| **All** | **47** | **21** | **11** | **5** | **10** |

**Overall:** the password, throttling, MFA, passkey and recovery mechanics are strong and well tested. Highlights:
- Argon2id hashing with an optional pepper.
- A device-cookie throttle that cannot be turned into a lockout weapon, equal-cost checks for unknown names, and one error message.
- Replay-proof TOTP and backup codes.
- Single-use, account-bound passkey challenges.
- Admin reset codes the Admin never sees turn into a password, and a 24-hour separation between recovery steps.

Compliance is held back by **configuration that is off by default**, a few **missing features**, and **one confirmed storage weakness**:

1. **MFA is off by default** (`MFA_MODE=off`). Even under `enforce` it applies only to roles in `MFA_REQUIRED_ROLES`. As shipped, password-only sign-in is the norm, so **L2 (6.3.3) is not met** until MFA is enforced for every role.
2. **Common/breached-password screening needs an operator-supplied file**, and defaults to `log` (accepted). There is no built-in top-3000 list, so 6.2.4 (L1) and 6.2.12 (L2) are not met as shipped.
3. **No context-specific word list** (6.1.2, 6.2.11).
4. **Backup codes are 80-bit and stored as unsalted SHA-256** (6.5.2: below 112 bits, a salted password hash is required).
5. **No user notifications** of suspicious sign-ins or of credential changes (6.3.5, 6.3.7, both L3). Phase 4 alerts are log-only for operators.

**Claimable level:**
- **Level 1: not yet, but close.** The three PARTIAL items are fixable:
  - 6.2.4 needs a bundled common-password list, or the breached list configured in `enforce` mode;
  - 6.2.8 needs a decision on NFKC normalisation;
  - 6.4.1 needs a decision on operator-set initial passwords.
- **Level 2: no.** MFA must be enforced for all roles, plus the context word list and the backup-code hashing fix.
- **Level 3: no.** User notifications, hardware-backed factors as a requirement, and the items above.

---

## B. Requirement-by-requirement assessment

Format for each requirement: **Status** · Level, then the implementation, evidence, the gap or the reason it passes, the recommended action, and whether live verification is needed.

### V6.1 Authentication documentation

**6.1.1: Anti-automation and rate limiting documented, preventing malicious lockout.** **PASS** · L1
- *Implementation:* OWASP device-cookie throttle with progressive cooldown and a database-shared store. There is deliberately no per-IP lock, because the hospital shares one IP. A concurrency cap on password hashing.
- *Evidence:*
  - `README.md` "Sign-in throttling" section;
  - the `backend/app/services/login_limits.py` module docstring;
  - Phase 4 WAF runbook, `MediBytes_Phase_4_Implementation_Report.md` §5;
  - tests: `test_phase2_auth.py::test_an_unknown_name_cools_down_exactly_like_a_real_account`, `test_simultaneous_wrong_attempts_from_one_trusted_browser_get_exactly_its_limit`, `test_simultaneous_right_and_wrong_attempts_sign_in_the_trusted_browser`, `test_trusted_browsers_keep_their_own_check_slots_when_unknown_browsers_flood`.
- *Gap:* none in substance. `README.md` line 106 still says "the in-memory sign-in throttle", but the throttle is database-backed (`login_throttle` table). This is a documentation inconsistency (section C, L-3).
- *Action:* correct that sentence. *Live verification:* WAF and edge rules once deployed.

**6.1.2: List of context-specific words documented.** **FAIL** · L2
- *Implementation:* none. `check_password_policy` (`auth.py`) applies length and the breached list only.
- *Gap:* no list of hospital, product, system or role words (for example "medibytes", "hospital", ward names, staff ids).
- *Action:* document a list (with the hospital) and enforce it (6.2.11). *Live:* no.

**6.1.3: All authentication pathways documented together, with their strength.** **PARTIAL** · L2
- *Pathways found in code:*
  1. password (`POST /api/auth/login`);
  2. password + TOTP or backup code (`/api/auth/login/mfa`);
  3. password + passkey (`/api/auth/login/passkey*`);
  4. local demo one-click sign-in (`local_demo.py`): **no password, no MFA**, development and loopback only;
  5. test identity `X-User-Id`: only with `MEDIBYTES_ENV=test`, refused outside pytest (`config.startup_problems`);
  6. machine-to-machine `X-System-Secret` (`identity.system_secret_ok`): system routes only;
  7. password reset code (`/api/auth/reset`): sets a password, does not sign in.
- *Evidence:* README sections "Password sign-in and the one-click buttons", "Two-step sign-in", "Passkeys", "Local demo sign-in", "Hospital system link"; `routes/auth.py`.
- *Gap:* each pathway is documented, but in separate places, with no single table of pathways, their strength and the controls enforced on each.
- *Action:* add one consolidated pathway table. *Live:* no.

### V6.2 Password security

**6.2.1: At least 8 characters; 15 strongly recommended.** **PASS** · L1
- *Implementation:* `MIN_PASSWORD_LENGTH = 15` (`auth.py`), counted after normalisation, on every way a password is set (operator command, self-service change, reset code).
- *Evidence:* `check_password_policy`; tests `test_phase2_mfa_and_accounts.py::test_a_new_password_follows_the_one_policy`, `test_phase1_auth_hardening.py::test_an_existing_shorter_password_still_signs_in`.
- *Note:* passwords set before Phase 1 (12-character minimum) keep working until changed; this is documented.

**6.2.2: Users can change their password.** **PASS** · L1
- `POST /api/auth/password` (`routes/auth.py::change_password`), plus the UI in `AccountSecurity.tsx`.
- Test: `test_phase2_mfa_and_accounts.py::test_changing_ones_password_needs_the_current_one_and_ends_other_sessions`.

**6.2.3: Change requires the current and the new password.** **PASS** · L1
- `PasswordChange` body (`current_password`, `new_password`); a wrong current password gives 400; the change is refused without a real password session.
- Same test as 6.2.2.

**6.2.4: Check against at least the top 3000 passwords.** **PARTIAL** · L1
- *Implementation:* `breached_passwords.py` screens every new password against an operator-supplied SHA-1 list (`BREACHED_PASSWORDS_FILE`), with mode `off`, `log` or `enforce`.
- *Evidence:* `check_password_policy`; tests `test_phase2_mfa_and_accounts.py::test_screening_also_covers_the_command_line_and_reset_codes` and related.
- *Gap:*
  - no list is bundled, so **with the default configuration nothing is checked**;
  - the default mode `log` accepts a match;
  - if the file cannot be read, the password is accepted with a warning (fail open).
- *Action:*
  - ship a top-passwords list filtered to 15+ characters inside the app, so the L1 check exists without configuration;
  - set `enforce` once the hospital approves the list;
  - consider failing closed when a configured list is unreadable.
- *Live:* confirm the production file and mode.

**6.2.5: Any composition allowed, no character-class rules.** **PASS** · L1
- No composition rules in `check_password_policy`.
- Audit probe: lower-case words with spaces, and accented letters with emoji, were both accepted and signed in.

**6.2.6: Password fields use `type=password`.** **PASS** · L1
- `SignIn.tsx` (sign-in, reset form) and `AccountSecurity.tsx` (re-entry prompt, current and new password) all use `type="password"`.
- *Evidence:* code inspection only; there are no automated frontend tests.
- *Live:* a quick manual browser check is recommended.

**6.2.7: Paste and password managers allowed.** **PASS** · L1
- No `onPaste` or `onCopy` blocking anywhere in `frontend/src`.
- Fields carry `autoComplete="current-password"` or `"new-password"`, and `one-time-code` for MFA.
- No `maxLength` on password fields.
- *Evidence:* code inspection. *Live:* manual check with a password manager recommended.

**6.2.8: Password verified exactly as received (no truncation or case change).** **PARTIAL** · L1
- *Implementation:*
  - no truncation: over 1024 characters is refused (`MAX_PASSWORD_LENGTH`);
  - no case change;
  - **but** the password is NFKC-normalised before hashing (`normalise_password`). For legacy hashes, `_matches` also tries the raw string.
- *Evidence:* audit probe `test_6_2_8_no_case_change_or_truncation` (lower, upper, truncated and extended variants refused; 1025 characters refused).
- *Gap:* NFKC is a modification. NIST SP 800-63B recommends it, while ASVS 6.2.8 reads as "no modifications". This is a design conflict, not a bug.
- *Action:* **technical lead decision**: either document NFKC as the accepted deviation (NIST-aligned), or remove it. Removing it would make passwords typed on different keyboards differ.

**6.2.9: Passwords of at least 64 characters allowed.** **PASS** · L2
- Maximum is 1024. Audit probe: a 64-character and a 1024-character password were both set and used to sign in.

**6.2.10: No periodic rotation.** **PASS** · L2
- No password age or expiry field in the `users` model and no expiry logic in `auth.py`. Passwords change only by the person, an Admin reset code, or the operator command.

**6.2.11: The context word list is used.** **FAIL** · L2
- Not implemented (see 6.1.2).
- *Action:* add a context-word check to `check_password_policy`, case-insensitive and including the person's own id, name and email.

**6.2.12: Checked against breached passwords.** **PARTIAL** · L2
- Implemented and tested (see 6.2.4): offline only, no outbound call.
- *Gap:* needs `BREACHED_PASSWORDS_FILE` (for example the HIBP download, hospital approval) and `enforce`; it defaults to `log` and no file.
- *Live:* confirm the production configuration.

### V6.3 General authentication security

**6.3.1: Credential-stuffing and brute-force controls implemented as documented.** **PASS** · L1
- *Implementation:*
  - per-name and per-device counters, shared in the `login_throttle` table with atomic conditional updates;
  - progressive cooldown up to 15 minutes;
  - a cap on concurrent hashing (503 when busy);
  - MFA codes, passkeys and reset codes count in the same throttle;
  - Phase 4 log-only detection of spraying and bursts.
- *Evidence:* `login_limits.py`, `routes/auth.py`; the many tests in `test_phase2_auth.py`; `test_phase4_security_alerts.py`; CI green.

**6.3.2: No default accounts (root, admin, sa).** **PASS** · L1
- *Implementation:* staff accounts are a fixed directory of named people (`identity.DIRECTORY`, for example `u_meera`). No seed sets a password: passwords come only from `python -m app.set_password` (typed by the operator, not echoed) or a reset code. An account without a password cannot sign in.
- The local demo one-click sign-in (role key "admin" maps to `u_meera`) needs all of the following:
  - `LOCAL_DEMO_LOGIN=1`;
  - `MEDIBYTES_ENV=development`;
  - a loopback host and client;
  - no hosting-platform variables;
  - a local database.

  Otherwise it fails closed (`local_demo.environment_problem`, `request_problem`).
- *Live:* confirm `LOCAL_DEMO_LOGIN` is unset in production.

**6.3.3: MFA (or combined factors) required for access.** **PARTIAL** · L2
- *Implementation:* TOTP plus backup codes, and passkeys as an alternative second factor.
  - `MFA_MODE`: `off` (default), `log` (asks only people who enrolled), `enforce` (people in `MFA_REQUIRED_ROLES` must enrol at their next sign-in).
- *Evidence:* `mfa.py::sign_in_step`, `has_second_factor`, `required_for`; `test_phase2_mfa_and_accounts.py`; `test_phase3_passkeys.py`.
- *Gap:* off by default. Even `enforce` covers only the listed roles, so a role left out signs in with a password only. **A disabled feature does not satisfy L2.**
- *Action:* enforce MFA for **all** roles in production after the approved rollout (Admin first). A documented rationale is needed for any role left out.
- *Live:* confirm `MFA_MODE=enforce` and the full role list in production.

**6.3.4: No undocumented pathways; consistent strength.** **PARTIAL** · L2
- *Implementation:* every pathway is gated in code (see 6.1.3).
  - The test identity is refused outside pytest.
  - The system secret only reaches system-only routes.
  - The local demo login is passwordless and skips MFA, but is restricted to a developer machine.
- *Gap:*
  - strength is not uniform by design: the local demo has no password, and MFA is per role;
  - the documentation is scattered (6.1.3).
- *Action:* the consolidated pathway table, plus an explicit rationale for the local demo exception.
- *Live:* confirm the demo login is unavailable on the deployed host (try it from outside: expect it to be unavailable).

**6.3.5: Users notified of suspicious authentication attempts.** **FAIL** · L3
- *Implementation:* Phase 4 `security_alerts.py` writes operator alerts to the log only. There is no notification to the affected user: no in-app banner, no email (there is no email infrastructure, by design). "Your sessions" lists sessions but doesn't notify.
- *Gap:* log-only monitoring is not user notification.
- *Action:* an in-app notice at next sign-in, for example "3 failed attempts since your last sign-in" or "a new session started". Email or SMS would need hospital approval.

**6.3.6: Email not used as an authentication factor.** **PASS** · L3
- Email is accepted only as an alternative *user name* (`auth._account`). No email codes or links; an email reset flow is deliberately excluded.

**6.3.7: Users notified after credential changes.** **FAIL** · L3
- *Implementation:* password change, reset-code use, MFA reset, passkey add/remove and session revocation are all audited (`add_audit`) and end other sessions, but **the user is not notified**.
- *Action:* in-app notice on next sign-in, for example "your password was reset by an Admin on …" or "a passkey was added".

**6.3.8: Valid users not deducible from failures (messages, codes, timing).** **PARTIAL** · L3
- *Implementation:*
  - login: one message and one status for an unknown name or a wrong password;
  - an unknown name runs the same Argon2 check (`_DUMMY_HASH`) and the same throttle;
  - reset codes: one `INVALID` message for every failure.
- *Evidence:*
  - `test_phase2_auth.py::test_a_wrong_password_or_unknown_name_is_refused_with_one_message`, `test_an_unknown_name_cools_down_exactly_like_a_real_account`, `test_an_unknown_name_with_a_device_cookie_answers_like_a_real_one`;
  - `test_phase1_auth_hardening.py::test_an_unknown_name_costs_as_many_checks_as_a_known_one`.
- *Gap:*
  - the reset-code path is not cost-equalised (no hash work either way), and its timing was not measured;
  - no live timing measurement exists for login.
  - The MFA and passkey steps reveal that the password was right, which is inherent to two-step sign-in and acceptable.
- *Action:* a timing measurement on a production-like host; equalise the reset-code path if a difference shows. *Live:* yes.

### V6.4 Authentication factor lifecycle and recovery

**6.4.1: Initial passwords and activation codes random, short-lived, never long-term.** **PARTIAL** · L1
- *Implementation:*
  - **Admin reset codes:** 256-bit CSPRNG (`secrets.token_bytes(32)`), 15 minutes, single use (conditional UPDATE), stored as SHA-256. The person then chooses their own password under the policy. This is compliant.
  - **Initial passwords:** set by the operator with `python -m app.set_password`. The operator **chooses** the password, and it can become the long-term password with **no forced change** at first sign-in.
- *Evidence:* `password_reset.py` (`RESET_CODE_BYTES=32`, `RESET_CODE_MINUTES=15`); tests `test_a_reset_code_sets_a_new_password_once_and_ends_every_session`, `test_only_the_hash_of_a_reset_code_is_stored`, `test_a_reset_code_expires_after_15_minutes`; `set_password.py`.
- *Action:* onboard new staff with an Admin reset code instead of the operator command, or add "must change at first sign-in" for operator-set passwords. **Lead decision.**

**6.4.2: No password hints or secret questions.** **PASS** · L1
- None exist in the models, routes or UI.

**6.4.3: Forgotten-password reset does not bypass MFA.** **PASS** · L2
- *Implementation:* the reset code only sets a new password and never signs in; the authenticator and passkeys are untouched. The 24-hour separation stops one Admin from issuing a reset code and also resetting the person's authenticator (H2).
- *Evidence:*
  - audit probe `test_6_4_3_a_reset_code_does_not_bypass_the_authenticator` (passed: the next sign-in still asks for the second step);
  - `test_one_admin_cannot_reset_the_authenticator_then_issue_a_reset_code`, `test_one_admin_cannot_issue_a_reset_code_then_reset_the_authenticator`.
- *Action:* add the probe as a permanent test (section F).

**6.4.4: Lost MFA factor requires identity proofing at enrolment strength.** **PARTIAL** · L2
- *Implementation:* only an Admin (after password re-entry) or the operator can reset a person's factors. Nobody can reset their own. The reset is audited, ends all sessions, and is subject to the 24-hour separation.
- *Gap:* identity proofing is an in-person **procedure**, not something code can show. Enrolment has no recorded proofing step either.
- *Action:* a written recovery procedure (who checks ID, how, what is recorded), approved by the hospital. *Live:* procedural audit.

**6.4.5: Renewal reminders before an authentication mechanism expires.** **NOT APPLICABLE** · L3
- No authenticator expires: passwords don't (6.2.10), and TOTP seeds, backup codes and passkeys have no expiry. Session lifetime is not an authenticator.

**6.4.6: Admin can start a reset but cannot choose or know the user's password.** **PARTIAL** · L3
- *Implementation:* the in-app Admin path issues a one-time code, and the user chooses the password, so this part passes. **But** the operator command `app.set_password` lets the server operator choose a user's password.
- *Action:* restrict `set_password` to bootstrapping the first Admin, or combine it with a forced change at first sign-in. **Lead decision.**

### V6.5 General multi-factor requirements

**6.5.1: Lookup secrets and TOTP usable once.** **PASS** · L2
- *Implementation:*
  - TOTP: `last_step` with a conditional UPDATE, so no step is accepted twice, even concurrently;
  - backup codes: marked used by a conditional UPDATE;
  - reset codes and passkey challenges: single use.
- *Evidence:* `test_phase2_mfa_and_accounts.py::test_a_code_is_never_accepted_twice`, `test_the_same_code_sent_twice_at_once_signs_in_only_once`, `test_the_same_code_used_twice_at_once_works_once`; passkey single-use tests in `test_phase3_passkeys.py`.

**6.5.2: Lookup secrets below 112 bits hashed with a salted password hash.** **FAIL** · L2
- *Implementation:* backup codes have **80 bits** (`BACKUP_CODE_BYTES = 10`) and are stored as **unsalted SHA-256** (`mfa._backup_hash`).
- Reset codes (256 bits, SHA-256) are compliant: 112 bits or more allows a standard hash.
- *Gap:* confirmed. Below 112 bits requires an approved password hash with a 32-bit or larger salt.
- *Impact:* with a database copy, 80-bit codes are still impractical to brute-force, so the practical risk is low. But it is a clear non-conformance.
- *Action:* either raise backup codes to 112 bits or more (for example 15 random bytes, 24 base32 characters) and keep SHA-256, or hash them with Argon2id and a per-code salt. Existing codes need regenerating.

**6.5.3: CSPRNG for lookup secrets and TOTP seeds.** **PASS** · L2
- `secrets.token_bytes` for TOTP seeds (`mfa.new_seed`), backup codes and reset codes; `os.urandom` for passkey challenges and nonces.

**6.5.4: Lookup secrets of at least 20 bits.** **PASS** · L2
- Backup codes 80 bits; reset codes 256 bits.

**6.5.5: TOTP lifetime at most 30 s; out-of-band at most 10 min.** **PARTIAL** · L2
- *Implementation:* TOTP period 30 s, but `ACCEPTED_STEPS = (0, -1)` also accepts the previous step, so a code can be accepted for up to about 60 s. No out-of-band mechanism exists. Passkey challenges last 5 minutes.
- *Evidence:* `mfa.py`; test `test_only_the_current_and_previous_step_are_accepted`.
- *Gap:* accepting the previous step is a documented roadmap decision for clock drift, but it exceeds a strict 30-second lifetime.
- *Action:* **lead decision**: accept and document the deviation, or drop to the current step only. That would raise sign-in failures for drifted phones.

**6.5.6: Any factor can be revoked if lost or stolen.** **PASS** · L3
- Admin "Reset authenticator and passkeys" or `python -m app.reset_mfa` removes TOTP, backup codes and every passkey, and ends sessions.
- The user can remove their own passkeys, replace backup codes, and end other sessions.
- *Evidence:* `test_an_admin_reset_clears_the_authenticator_and_ends_every_session`, `test_the_operator_command_line_resets_an_authenticator`, passkey removal tests.
- *Note:* a user cannot remove their own TOTP. Revocation goes through an Admin, which is acceptable for this requirement.

**6.5.7: Biometrics only as a second factor.** **PASS** · L3
- Passkeys (which may unlock by biometric) are only a second step after the password (`resident_key=DISCOURAGED`, `user_verification=PREFERRED`; `passkeys.py`). No biometric-only path exists.

**6.5.8: TOTP checked against a trusted time source.** **PASS** · L3
- `mfa._epoch = time.time`: the server clock, never a client-supplied time.
- *Live:* confirm the host keeps NTP time.

### V6.6 Out-of-band mechanisms

**6.6.1–6.6.4: PSTN/SMS OTP, binding, brute force, push bombing.** **NOT APPLICABLE** · L2/L2/L2/L3
- MediBytes has no SMS, phone, email-code or push mechanism. SMS OTP is excluded by a project decision. Out-of-band requirements apply only if one is added.

### V6.7 Cryptographic authentication

**6.7.1: Certificates verifying cryptographic assertions protected from modification.** **NOT APPLICABLE** · L3
- *Implementation:* passkeys use attestation `none`, so no attestation certificates are stored or verified. Assertions are verified against each credential's **public key** in `passkey_credentials`, protected by forced tenant RLS.
- *Note:* the application login can UPDATE that table, so the stored public keys rely on database access control rather than immutability. Consider this if L3 is targeted.

**6.7.2: Challenge nonce at least 64 bits and unique.** **PASS** · L3
- 32-byte random challenges, single use, 5 minutes, bound to the person and the purpose (`passkeys._new_challenge`, `_take_challenge`). Covered by tests in `test_phase3_passkeys.py`.

### V6.8 Identity providers

**6.8.1–6.8.4: Multiple IdPs, assertion signatures, SAML replay, acr/amr/auth_time.** **NOT APPLICABLE** · L2
- No federated sign-in (no OIDC, SAML or SSO) exists. These apply if hospital SSO is introduced; see `MediBytes_Future_Cloud_Security_Protocols_and_Integration_Roadmap.md`.

### Summary table

| ID | Level | Status | Short finding |
|---|---|---|---|
| 6.1.1 | 1 | PASS | Throttle documented and tested; README line 106 stale |
| 6.1.2 | 2 | FAIL | No context-specific word list |
| 6.1.3 | 2 | PARTIAL | Pathways documented separately, no single table |
| 6.2.1 | 1 | PASS | 15-character minimum |
| 6.2.2 | 1 | PASS | Self-service change |
| 6.2.3 | 1 | PASS | Current password required |
| 6.2.4 | 1 | PARTIAL | No bundled list; operator file and `log` mode by default |
| 6.2.5 | 1 | PASS | No composition rules (probe) |
| 6.2.6 | 1 | PASS | `type=password` everywhere (code) |
| 6.2.7 | 1 | PASS | Paste and managers allowed (code) |
| 6.2.8 | 1 | PARTIAL | No truncation or case change; NFKC normalisation |
| 6.2.9 | 2 | PASS | Up to 1024 characters (probe) |
| 6.2.10 | 2 | PASS | No rotation |
| 6.2.11 | 2 | FAIL | No context-word check |
| 6.2.12 | 2 | PARTIAL | Breached list needs file and `enforce` |
| 6.3.1 | 1 | PASS | Device-cookie throttle, shared store |
| 6.3.2 | 1 | PASS | No default credentials; demo login fenced |
| 6.3.3 | 2 | PARTIAL | MFA off by default; per role |
| 6.3.4 | 2 | PARTIAL | Pathways gated; strength not uniform; docs scattered |
| 6.3.5 | 3 | FAIL | Alerts log-only, no user notice |
| 6.3.6 | 3 | PASS | No email factor |
| 6.3.7 | 3 | FAIL | No notice after credential changes |
| 6.3.8 | 3 | PARTIAL | Login equalised; reset path not; no live timing |
| 6.4.1 | 1 | PARTIAL | Reset codes compliant; operator-set initial passwords |
| 6.4.2 | 1 | PASS | No hints or KBA |
| 6.4.3 | 2 | PASS | Reset keeps MFA (probe) |
| 6.4.4 | 2 | PARTIAL | Identity proofing procedural only |
| 6.4.5 | 3 | N/A | Nothing expires |
| 6.4.6 | 3 | PARTIAL | Admin path compliant; operator command chooses passwords |
| 6.5.1 | 2 | PASS | Single use, concurrency-safe |
| 6.5.2 | 2 | FAIL | 80-bit backup codes, unsalted SHA-256 |
| 6.5.3 | 2 | PASS | CSPRNG |
| 6.5.4 | 2 | PASS | 80 or 256 bits |
| 6.5.5 | 2 | PARTIAL | TOTP previous step accepted (about 60 s) |
| 6.5.6 | 3 | PASS | Admin and user revocation |
| 6.5.7 | 3 | PASS | Passkey only as second factor |
| 6.5.8 | 3 | PASS | Server clock |
| 6.6.1 | 2 | N/A | No SMS or phone |
| 6.6.2 | 2 | N/A | No out-of-band |
| 6.6.3 | 2 | N/A | No out-of-band |
| 6.6.4 | 3 | N/A | No push |
| 6.7.1 | 3 | N/A | No certificates (attestation none) |
| 6.7.2 | 3 | PASS | 256-bit single-use challenges |
| 6.8.1 | 2 | N/A | No IdP |
| 6.8.2 | 2 | N/A | No IdP |
| 6.8.3 | 2 | N/A | No IdP |
| 6.8.4 | 2 | N/A | No IdP |

---

## C. Confirmed bugs and security gaps

Confirmed defects in code or documentation, kept separate from missing features and configuration:

| ID | Severity | Requirement | Evidence | Impact | Recommended fix |
|---|---|---|---|---|---|
| M-1 | **Medium** | 6.5.2 | `mfa.py`: `BACKUP_CODE_BYTES = 10` (80 bits), `_backup_hash` = unsalted SHA-256 | Non-conformance. With a stolen database, 80-bit codes remain impractical to brute-force, so the real risk is low, but the storage is weaker than ASVS requires | Raise to 112 bits or more, or use Argon2id with a salt; regenerate existing codes |
| L-1 | Low | 6.2.4 / 6.2.12 | `breached_passwords.is_breached`: an unreadable configured file means the password is accepted with a warning | A misconfigured or missing list silently disables screening | Fail closed (refuse to start, or refuse the password) when a configured list is unreadable |
| L-2 | Low | 6.3.8 | `password_reset.use`: no equal-cost work for an unknown name versus a known one with a wrong code | Possible small timing difference (not measured) | Measure; equalise if needed |
| L-3 | Low (doc) | 6.1.1 | `README.md` line 106: "the in-memory sign-in throttle" | Misleading: the throttle is database-backed and shared | Correct the sentence |

No Critical or High defects were found.

## D. Partially implemented features

| Feature | Exists | Missing for ASVS |
|---|---|---|
| MFA (TOTP, backup codes, passkeys) | Fully built and tested | Off by default; `enforce` only for listed roles (6.3.3) |
| Breached / common-password screening | Built and tested, offline | No bundled list; `log` by default (6.2.4, 6.2.12) |
| Suspicious-login detection (Phase 4) | Log-only alerts with de-duplication | User notification (6.3.5) |
| Audit of credential changes | Every change audited; other sessions ended | User notification (6.3.7) |
| Initial-password and reset lifecycle | Admin reset codes compliant | Operator-chosen passwords without a forced change (6.4.1, 6.4.6) |
| MFA recovery | Admin or operator only, re-entry, 24-hour separation, audited | Written identity-proofing procedure (6.4.4) |
| Pathway documentation | Each pathway documented | One consolidated table (6.1.3, 6.3.4) |
| TOTP | Replay-proof, server time | Strict 30-second lifetime (6.5.5: previous step accepted) |
| Password normalisation | No truncation or case change | NFKC deviation decision (6.2.8) |

## E. Manual or live verification required

1. Production configuration:
   - `MFA_MODE=enforce` with every role in `MFA_REQUIRED_ROLES`;
   - `BREACHED_PASSWORDS_FILE` present and `BREACHED_PASSWORDS_MODE=enforce`;
   - `LOCAL_DEMO_LOGIN` unset;
   - `MEDIBYTES_ENV=production`.
2. The local demo login is unavailable on the deployed host (request from outside).
3. Response timing for login and reset with unknown versus known names, on a production-like host (6.3.8).
4. Browser checks: masking, paste and password-manager autofill on every password field (6.2.6, 6.2.7).
5. Host time synchronisation (NTP) for TOTP (6.5.8).
6. Hospital procedure for identity proofing at enrolment and after a lost factor (6.4.4).
7. Cookies, HSTS and passkeys on the real HTTPS hostname. Outside V6, but required for the passkey pathway.
8. Clinical and hospital approval for any user-notification channel (6.3.5, 6.3.7).

## F. Recommended fix priority

1. **Critical security fixes:** none found.
2. **High-priority fixes:**
   - enforce MFA for all roles in production (6.3.3); this is configuration plus the approved rollout;
   - provide the common/breached-password list and switch to `enforce`, ideally with a bundled top-passwords list so L1 holds without configuration (6.2.4, 6.2.12).
3. **Medium-priority improvements:**
   - M-1, backup-code entropy or hashing (6.5.2);
   - context-specific word list and check (6.1.2, 6.2.11);
   - onboarding through reset codes, or a forced first change for operator-set passwords (6.4.1, 6.4.6);
   - in-app user notifications of suspicious attempts and credential changes (6.3.5, 6.3.7; L3, but valuable);
   - add the 6.4.3 audit probe as a permanent test.
4. **Low-priority documentation and configuration:**
   - consolidated authentication-pathway table (6.1.3, 6.3.4);
   - decisions recorded for NFKC (6.2.8) and the TOTP previous step (6.5.5);
   - L-1 (fail closed on an unreadable list), L-2 (reset-path timing), L-3 (README throttle sentence);
   - written MFA-recovery identity-proofing procedure (6.4.4).

**Decisions needing the technical lead or the hospital:** NFKC normalisation (6.2.8); TOTP previous-step acceptance (6.5.5); operator-set passwords (6.4.1, 6.4.6); the MFA role list (6.3.3); breached-list source and mode (6.2.12); notification channel (6.3.5, 6.3.7); identity-proofing procedure (6.4.4); context-word list contents (6.1.2).

## G. Final compliance matrix

| ID | L | PASS | PARTIAL | FAIL | N/V | N/A |
|---|---|---|---|---|---|---|
| 6.1.1 | 1 | ✔ | | | | |
| 6.1.2 | 2 | | | ✔ | | |
| 6.1.3 | 2 | | ✔ | | | |
| 6.2.1 | 1 | ✔ | | | | |
| 6.2.2 | 1 | ✔ | | | | |
| 6.2.3 | 1 | ✔ | | | | |
| 6.2.4 | 1 | | ✔ | | | |
| 6.2.5 | 1 | ✔ | | | | |
| 6.2.6 | 1 | ✔ | | | | |
| 6.2.7 | 1 | ✔ | | | | |
| 6.2.8 | 1 | | ✔ | | | |
| 6.2.9 | 2 | ✔ | | | | |
| 6.2.10 | 2 | ✔ | | | | |
| 6.2.11 | 2 | | | ✔ | | |
| 6.2.12 | 2 | | ✔ | | | |
| 6.3.1 | 1 | ✔ | | | | |
| 6.3.2 | 1 | ✔ | | | | |
| 6.3.3 | 2 | | ✔ | | | |
| 6.3.4 | 2 | | ✔ | | | |
| 6.3.5 | 3 | | | ✔ | | |
| 6.3.6 | 3 | ✔ | | | | |
| 6.3.7 | 3 | | | ✔ | | |
| 6.3.8 | 3 | | ✔ | | | |
| 6.4.1 | 1 | | ✔ | | | |
| 6.4.2 | 1 | ✔ | | | | |
| 6.4.3 | 2 | ✔ | | | | |
| 6.4.4 | 2 | | ✔ | | | |
| 6.4.5 | 3 | | | | | ✔ |
| 6.4.6 | 3 | | ✔ | | | |
| 6.5.1 | 2 | ✔ | | | | |
| 6.5.2 | 2 | | | ✔ | | |
| 6.5.3 | 2 | ✔ | | | | |
| 6.5.4 | 2 | ✔ | | | | |
| 6.5.5 | 2 | | ✔ | | | |
| 6.5.6 | 3 | ✔ | | | | |
| 6.5.7 | 3 | ✔ | | | | |
| 6.5.8 | 3 | ✔ | | | | |
| 6.6.1 | 2 | | | | | ✔ |
| 6.6.2 | 2 | | | | | ✔ |
| 6.6.3 | 2 | | | | | ✔ |
| 6.6.4 | 3 | | | | | ✔ |
| 6.7.1 | 3 | | | | | ✔ |
| 6.7.2 | 3 | ✔ | | | | |
| 6.8.1 | 2 | | | | | ✔ |
| 6.8.2 | 2 | | | | | ✔ |
| 6.8.3 | 2 | | | | | ✔ |
| 6.8.4 | 2 | | | | | ✔ |
| **Total** | | **21** | **11** | **5** | **0** | **10** |

**Per level:**

| Level | Total | PASS | PARTIAL | FAIL | N/A |
|---|---|---|---|---|---|
| L1 | 13 | 10 | 3 | 0 | 0 |
| L2 | 22 | 6 | 6 | 3 | 7 |
| L3 | 12 | 5 | 2 | 2 | 3 |
| **All** | **47** | **21** | **11** | **5** | **10** |

Claiming a level requires every requirement at that level **and all lower levels** to pass (or be not applicable). On this evidence: **L1 not yet (3 PARTIAL), L2 no, L3 no.**

## H. Remediation status (25 December 2026)

Working tree on `feat/audit-improvements` (base `4586498`), **uncommitted, not deployed, not production-verified**. Sections A–G above are the original audit and are unchanged. Only items that need no technical-lead or hospital decision were implemented; the rest are blocked on the decisions in H.4.

### H.1 Changes made

| Req. / finding | Change | Files |
|---|---|---|
| 6.5.2 / M-1 | New backup codes are 15 random bytes (120 bits, 24 characters); SHA-256 storage is now within ASVS (≥ 112 bits). Codes issued before the change (80 bits) still work until used or replaced | `backend/app/services/mfa.py` |
| 6.1.2, 6.2.11 | Context-word check in the one password policy (`auth.check_password_policy`), so self-service change, reset code and `set_password` all apply it: product name, the person's own user id and name, and `PASSWORD_CONTEXT_WORDS` (hospital list) are taken out, any case; fewer than 15 characters left is refused. Long passphrases containing a context word are accepted | `backend/app/services/auth.py`, `backend/app/config.py`, `backend/.env.example` |
| 6.2.12 / L-1 | A configured breached list that becomes unreadable now fails closed in `enforce` (password refused, reset code not spent); `log` only reports. Start-up already refused a missing file | `backend/app/services/breached_passwords.py` |
| 6.3.8 / L-2 | The reset-code lookup runs for unknown names and malformed codes too, so every wrong answer does the same database work | `backend/app/services/password_reset.py` |
| 6.3.3 | Production start-up warning while `MFA_MODE` is not `enforce` for every role, or breached screening is not enforced (warning only, never refuses) | `backend/app/config.py`, `backend/app/main.py` |
| 6.4.3 | The audit probe is now a permanent test | `backend/tests/test_asvs_v6_remediation.py` |
| 6.1.3, 6.3.4 | One table of every sign-in pathway with its strength and controls | `README.md` |
| 6.1.1 / L-3 | README no longer calls the throttle in-memory; `set_password` minimum corrected from 12 to 15 | `README.md` |

### H.2 Test evidence (local, SQLite)

* `backend/tests/test_asvs_v6_remediation.py`: **14 passed** – 120-bit codes single use; an old-format code works once; context passwords refused (product name, any case, own name, own id); long passphrase accepted; another person's name not refused; configured hospital words refused; context check on self-service change, reset code (refusal does not spend the code) and `set_password`; unreadable list refuses a reset without spending the code; unknown name, malformed code and wrong code run the same number of reset-code queries; reset code does not bypass an enrolled authenticator; production notices.
* `test_phase2_mfa_and_accounts.py`: the test that asserted an unreadable list never blocks was replaced by one asserting fail-closed in `enforce` and accept in `log`.
* Adjacent regression (one run): Phase 1 auth hardening and security, Phase 2 auth and MFA/accounts, Phase 3 passkeys and sessions, Phase 4 pepper and alerts, AUD-01/13/19/20, local demo login, and the new file: **478 passed, 10 skipped, 0 failed**.
* **Not run:** PostgreSQL (skipped tests are PostgreSQL-only; CI will run them on push), the full suite, live timing, browser checks, any production check.

### H.3 Revised status

| Req. | Level | Was | Now | Why |
|---|---|---|---|---|
| 6.1.2 | L2 | FAIL | **PARTIAL** | List and check exist and are documented; the hospital's own words are not supplied yet |
| 6.1.3 | L2 | PARTIAL | **PASS** | All pathways in one README table |
| 6.2.4 | L1 | PARTIAL | PARTIAL | Bundled common-password list blocked on list source and licence |
| 6.2.8 | L1 | PARTIAL | PARTIAL | NFKC decision pending |
| 6.2.11 | L2 | FAIL | **PASS** | Documented words checked on every way a password is set (tests above); the hospital list content is tracked under 6.1.2 |
| 6.2.12 | L2 | PARTIAL | PARTIAL | Fails closed now; production needs an approved file and `enforce` (pending) |
| 6.3.3 | L2 | PARTIAL | PARTIAL | Start-up warning added; enforcement for all roles is a rollout decision and a production setting |
| 6.3.4 | L2 | PARTIAL | PARTIAL | Documented; demo sign-in must be confirmed unavailable on the host, and MFA enforced, before PASS |
| 6.3.5 | L3 | FAIL | FAIL | Blocked: notification events and wording |
| 6.3.7 | L3 | FAIL | FAIL | Blocked: notification events and wording |
| 6.3.8 | L3 | PARTIAL | PARTIAL | Code paths equalised; live timing on a production-like host still pending |
| 6.4.1 | L1 | PARTIAL | PARTIAL | Blocked: onboarding and bootstrap policy |
| 6.4.4 | L2 | PARTIAL | PARTIAL | Blocked: identity-proofing methods |
| 6.4.6 | L3 | PARTIAL | PARTIAL | Blocked: same as 6.4.1 |
| 6.5.2 | L2 | FAIL | **PARTIAL** | New codes compliant; older 80-bit codes stay valid until the grace-period decision is made and they are used or replaced |
| 6.5.5 | L2 | PARTIAL | PARTIAL | TOTP previous-step decision pending |

All other requirements are unchanged from section B (6.4.3 stays PASS, now with a permanent test).

| Level | Total | PASS | PARTIAL | FAIL | N/A |
|---|---|---|---|---|---|
| L1 | 13 | 10 | 3 | 0 | 0 |
| L2 | 22 | 8 | 7 | 0 | 7 |
| L3 | 12 | 5 | 2 | 2 | 3 |
| **All** | **47** | **23** | **12** | **2** | **10** |

No level can be claimed: L1 still has 6.2.4, 6.2.8 and 6.4.1 partial. Findings: M-1 partly resolved (new codes only), L-1 resolved, L-2 resolved in code (timing unmeasured), L-3 resolved.

### H.4 Decisions still required (implementation paused)

| # | Decision | Owner | Unblocks |
|---|---|---|---|
| 1 | Keep NFKC normalisation and document it as a NIST-aligned deviation, or remove it | Technical lead | 6.2.8 |
| 2 | Keep accepting the previous TOTP step, or current step only | Technical lead | 6.5.5 |
| 3 | MFA for all roles: role list, rollout dates, enrolment support | Technical lead / hospital | 6.3.3, 6.3.4 |
| 4 | Common and breached list: source, licence, size, date for `enforce` | Hospital / technical lead | 6.2.4, 6.2.12 |
| 5 | Hospital context words (name, wards, departments) for `PASSWORD_CONTEXT_WORDS` | Hospital | 6.1.2 |
| 6 | Onboarding through reset codes, and `set_password` limited to bootstrapping the first Admin | Technical lead | 6.4.1, 6.4.6 |
| 7 | Identity-proofing methods to record at MFA recovery | Hospital | 6.4.4 |
| 8 | User notifications: channel (in-app only recommended), events, wording | Hospital / technical lead | 6.3.5, 6.3.7 |
| 9 | Older backup codes: grace until used, or forced replacement (and by when) | Technical lead | 6.5.2 |

### H.5 Still pending production or live verification

`MFA_MODE=enforce` for every role; approved breached list in `enforce`; `LOCAL_DEMO_LOGIN` unset and demo sign-in unreachable on the host; login and reset timing for unknown versus known names; masking, paste and autofill in a browser; host NTP; identity-proofing walk-through; cookies, HSTS and passkeys on the real HTTPS host.

## I. Remediation status, second batch (25 December 2026)

Working tree on `feat/audit-improvements` (base `4586498`), **uncommitted, not deployed, not production-verified**. Section H is kept as it was. This batch built every remaining piece that needs no policy choice. Where a policy choice is needed, the code now offers it as a setting whose default keeps today's behaviour, so the lead's or hospital's decision is a configuration change with tests already in place. No policy was chosen and no protection was weakened.

### I.1 Changes made

| Req. | Change | Files |
|---|---|---|
| 6.3.5, 6.3.7 | In-app sign-in security notices, **off by default** (`USER_NOTICES=off|on`). Credential changes (password change or reset, reset code issued, authenticator set up, new backup codes, authenticator reset, passkey added, removed or blocked) are written by `add_audit` in the same transaction as the change, so every route and operator command is covered. Failed sign-ins naming a real account, and a right password with a wrong second step, are written on the security-alert background thread and add to one counting notice. Owner-only read and dismiss; another person's notice answers 404 like a missing one. New table `user_notices` (migration `0019_user_notices`) with forced tenant row-level security, mirrored in the clinical schema. Wording is in one place and marked provisional. Banner in the app shell | `backend/app/services/user_notices.py`, `backend/app/services/timeline.py`, `backend/app/services/security_alerts.py`, `backend/app/services/security_events.py`, `backend/app/routes/auth.py`, `backend/app/models.py`, `backend/alembic/versions/0019_user_notices.py`, `backend/alembic/sql/0019_user_notices.sql`, `docs/postgresql/clinical-db/schema.sql`, `frontend/src/components/AccountSecurity.tsx`, `frontend/src/components/Shell.tsx` |
| 6.4.1, 6.4.6 | `python -m app.issue_reset_code <user_id>`: the operator issues the same one-time code as an Admin (issued by `operator`, audited as the operator command line), and the person chooses their own password. `SET_PASSWORD_BOOTSTRAP_ONLY=1` (default `0`) limits `set_password` to the first Admin while nobody has a password, and refuses before asking for one | `backend/app/issue_reset_code.py`, `backend/app/set_password.py`, `backend/app/services/password_reset.py` |
| 6.4.4 | An authenticator reset records how identity was checked (10–300 characters) in the `mfa_reset` audit entry, from the Admin dialog and from `reset_mfa --identity-check`. `MFA_RESET_REQUIRES_IDENTITY_CHECK=1` (default `0`) refuses a reset without it | `backend/app/services/mfa.py`, `backend/app/routes/accounts.py`, `backend/app/reset_mfa.py`, `frontend/src/components/AccountSecurity.tsx` |
| 6.5.5 | `TOTP_ACCEPT_PREVIOUS_STEP=0` accepts the current 30-second step only; default `1` keeps the approved roadmap window | `backend/app/services/mfa.py`, `backend/app/config.py` |
| 6.5.2 | `LEGACY_BACKUP_CODES_ACCEPTED=0` refuses the older 80-bit codes; default `1` keeps them valid until used or replaced | `backend/app/services/mfa.py`, `backend/app/config.py` |
| 6.3.8 | Local timing measurement (below); no code change needed beyond section H | — |
| — | Settings documented; migration head moved to `0019_user_notices` in the three tests and the SQLite import tool that pin it | `README.md`, `backend/.env.example`, `backend/app/config.py`, `backend/app/main.py` (H), `backend/tests/test_clinical_db_review.py`, `backend/tests/test_phase4_rls.py`, `backend/tools/migrate_sqlite.py` |

Not done, on purpose:
* **No password list was downloaded or bundled (6.2.4).** Choosing a source and confirming its licence is the hospital's decision. The existing offline mechanism (`BREACHED_PASSWORDS_FILE`, sorted SHA-1 lines) already accepts a common-password list converted to that format.
* **No change to NFKC (6.2.8):** removing it would change how existing non-ASCII passwords verify. This is a decision, not a fix.
* **No MFA enforcement or forced enrolment (6.3.3)**, as instructed.

### I.2 Test evidence

New tests in `backend/tests/test_asvs_v6_remediation.py` (14 from section H plus 14 here, **28 passed**):

| Test | Covers |
|---|---|
| `test_the_previous_step_can_be_switched_off` | 6.5.5 switch; the default keeps the previous step |
| `test_older_backup_codes_can_be_refused_while_new_ones_still_work` | 6.5.2 switch |
| `test_the_operator_issues_a_reset_code_and_never_learns_the_password` | 6.4.1 / 6.4.6: issued by `operator`, only the hash stored, audited, the person sets the password, single use |
| `test_bootstrap_only_mode_limits_set_password_to_the_first_admin`, `test_bootstrap_only_mode_allows_only_the_admin_when_nobody_has_a_password` | bootstrap rule; refuses before asking for a password |
| `test_an_admin_reset_records_the_identity_check`, `test_the_identity_check_can_be_made_required_for_the_app_and_the_operator` | 6.4.4 recorded; required mode refuses in the app and from the command line, with nothing reset |
| `test_notices_are_off_by_default` | 6.3.5 / 6.3.7 default |
| `test_every_credential_change_tells_its_owner_and_who_did_it`, `test_an_authenticator_reset_tells_its_owner` | 6.3.7 event coverage: set-up, new backup codes, reset code issued (by an Admin), reset, operator password change, authenticator reset; no password in any text |
| `test_notices_are_shown_to_and_dismissed_by_their_owner_only` | owner-only read and dismiss; 401 when signed out |
| `test_failed_attempts_on_a_real_account_make_one_counting_notice` | 6.3.5: 3 failed passwords give one notice with count 3; an unknown name gives none; a wrong second step after the right password |
| `test_a_notice_that_cannot_be_written_never_changes_a_sign_in` | a failed notice write does not affect sign-in |
| `test_an_unknown_notices_setting_refuses_to_start` | configuration check |

Regression runs (one each):
* **SQLite:** this file plus Phase 1 auth hardening and security, Phase 2 auth and MFA/accounts, Phase 3 passkeys, sessions and patient access, Phase 4 pepper, alerts and RLS, Phase 5 audit, clinical DB review, AUD-01/13/19/20, local demo login: **598 passed, 51 skipped (PostgreSQL-only), 0 failed.**
* **PostgreSQL 18** (local container), with `test_asvs_v6_remediation`, Phase 2 MFA/accounts, Phase 3 passkeys and sessions, Phase 1 auth hardening, Phase 4 alerts and RLS (every tenant table, the new one included, must have forced row-level security), Phase 5 audit and clinical DB review: plain schema **205 passed, 47 skipped**; clinical schema **248 passed, 4 skipped**; clinical schema as the restricted app login (no DELETE) **248 passed, 4 skipped**; **0 failed** in each.
* Frontend: `tsc --noEmit` clean (there is no frontend test script).

**6.3.8 local timing** (TestClient on SQLite, this laptop, 80 interleaved samples each, throttle cleared between calls): reset with a wrong code, known name median 32.1 ms (p10–p90 29.8–34.8) vs unknown name 31.1 ms (28.1–33.7); wrong password, known name 100.4 ms (94.5–113.3) vs unknown name 102.2 ms (97.2–113.1). The ranges overlap almost entirely. This is local evidence only, not the production-like measurement.

### I.3 Current status of the 14 open requirements

| Req. | Level | Original (24 Dec) | After H | Now | What stands between it and PASS |
|---|---|---|---|---|---|
| 6.1.2 | L2 | FAIL | PARTIAL | PARTIAL | The hospital's own context words (decision 5) |
| 6.2.4 | L1 | PARTIAL | PARTIAL | PARTIAL | An approved, licensed common-password list loaded in `enforce` (decision 4) |
| 6.2.8 | L1 | PARTIAL | PARTIAL | PARTIAL | NFKC decision (decision 1): accept as a documented deviation, or remove |
| 6.2.12 | L2 | PARTIAL | PARTIAL | PARTIAL | Approved breached list in `enforce` in production (decision 4, production check) |
| 6.3.3 | L2 | PARTIAL | PARTIAL | PARTIAL | `MFA_MODE=enforce` for every role in production (decision 3, production check) |
| 6.3.4 | L2 | PARTIAL | PARTIAL | PARTIAL | Demo sign-in confirmed unreachable on the host, and MFA enforced (production check) |
| 6.3.5 | L3 | FAIL | FAIL | **PARTIAL** | Built and tested; off until the events and wording are approved (decision 8) |
| 6.3.7 | L3 | FAIL | FAIL | **PARTIAL** | Built and tested; off until the events and wording are approved (decision 8) |
| 6.3.8 | L3 | PARTIAL | PARTIAL | PARTIAL | Timing on a production-like host (production check) |
| 6.4.1 | L1 | PARTIAL | PARTIAL | PARTIAL | `SET_PASSWORD_BOOTSTRAP_ONLY=1` and reset-code onboarding approved (decision 6) |
| 6.4.4 | L2 | PARTIAL | PARTIAL | PARTIAL | Hospital identity-proofing procedure; then `MFA_RESET_REQUIRES_IDENTITY_CHECK=1` (decision 7, procedural audit) |
| 6.4.6 | L3 | PARTIAL | PARTIAL | PARTIAL | Same as 6.4.1 (decision 6) |
| 6.5.2 | L2 | FAIL | PARTIAL | PARTIAL | Replacement date for older codes, then `LEGACY_BACKUP_CODES_ACCEPTED=0` (decision 9) |
| 6.5.5 | L2 | PARTIAL | PARTIAL | PARTIAL | TOTP decision (decision 2): `TOTP_ACCEPT_PREVIOUS_STEP=0`, or accept as a documented deviation |

| Level | Total | PASS | PARTIAL | FAIL | N/A |
|---|---|---|---|---|---|
| L1 | 13 | 10 | 3 | 0 | 0 |
| L2 | 22 | 8 | 7 | 0 | 7 |
| L3 | 12 | 5 | 4 | 0 | 3 |
| **All** | **47** | **23** | **14** | **0** | **10** |

**No level can be claimed.** No FAIL remains. Every PARTIAL now needs only one or more of three things: a lead or hospital decision, a licensed list, or production verification. **No further code change of its own can honestly move one to PASS.** The 10 N/A requirements are unchanged.

### I.4 Decisions, with the options the code now supports

| # | Decision | Options and security effect | Switch |
|---|---|---|---|
| 1 | NFKC (6.2.8) | Keep and record as a NIST SP 800-63B-aligned deviation: the same password works on any keyboard, but ASVS 6.2.8 stays PARTIAL unless the assessor accepts the deviation. Remove: strict ASVS, but existing non-ASCII passwords stop verifying and need resetting | none (a code change if removed) |
| 2 | TOTP previous step (6.5.5) | Keep: fewer failures from phone clock drift, a code lives about 60 s. Current only: strict 30 s, more failed sign-ins | `TOTP_ACCEPT_PREVIOUS_STEP` |
| 3 | MFA roles and dates (6.3.3) | All roles (Admin first): L2 met once live. Exceptions need a written rationale and leave 6.3.3 PARTIAL | `MFA_MODE`, `MFA_REQUIRED_ROLES` |
| 4 | Password lists (6.2.4, 6.2.12) | The hospital chooses the source and confirms its licence; converted to the sorted SHA-1 format, then `enforce`. An outbound breach API would need separate approval | `BREACHED_PASSWORDS_FILE`, `BREACHED_PASSWORDS_MODE` |
| 5 | Context words (6.1.2) | Hospital name, wards, departments, local terms | `PASSWORD_CONTEXT_WORDS` |
| 6 | Onboarding (6.4.1, 6.4.6) | Reset codes for everyone, `set_password` for the first Admin only: compliant. Keep operator-set passwords: stays PARTIAL | `SET_PASSWORD_BOOTSTRAP_ONLY` |
| 7 | Identity proofing (6.4.4) | Which checks are acceptable (in person with badge, a second Admin present, ...); then make the record mandatory | `MFA_RESET_REQUIRES_IDENTITY_CHECK` |
| 8 | Notifications (6.3.5, 6.3.7) | In-app only, as built (no outbound call); approve the events and the wording in `services/user_notices.py`; email or SMS would need separate approval | `USER_NOTICES` |
| 9 | Older backup codes (6.5.2) | Grace until used (today), or a date after which they are refused and owners make new ones | `LEGACY_BACKUP_CODES_ACCEPTED` |

### I.5 Still pending production or live verification

Unchanged from H.5, plus: run migration `0019_user_notices` and re-provision the app login so it can use the new table (`python -m app.provision_db_role medibytes_app`), and, once `USER_NOTICES=on`, check a notice appears for a real credential change on the deployed host.

## J. Third pass: closure review (25 December 2026)

Each of the 14 PARTIAL requirements was re-examined for anything that could still be closed with local resources and no policy decision. **None can honestly become PASS now.** Each needs a decision, production evidence, or both. Two tools were added so that the production evidence can be produced reliably, and a lead-approval checklist and production runbook were written: `docs/reports/security/MediBytes_ASVS_V6_Lead_Approval_and_Production_Checklist.md`.

### J.1 Changes made

| Req. | Change | Files |
|---|---|---|
| 6.2.4, 6.2.12 | `python -m app.build_password_list OUT --plain FILE --sha1 FILE`: turns an approved plain-text common-password list into the screening format (NFKC first, only passwords of 15+ characters kept, as ASVS 6.2.4 asks for passwords matching the policy) and streams in sorted HIBP SHA-1 files, merged, sorted and de-duplicated; refuses an unsorted or malformed hash file. No list was downloaded or bundled. | `backend/app/build_password_list.py` |
| 6.3.8 | `tools/measure_auth_timing.py BASE_URL --known-user ID`: interleaved known- and unknown-name measurements of failed sign-in and reset over HTTP for a production-like host, stopping at the first 429 (the throttle must be raised for the run); sends only fixed wrong passwords and random wrong codes. | `backend/tools/measure_auth_timing.py` |

### J.2 Test evidence

`backend/tests/test_asvs_v6_remediation.py`: **32 passed** (28 earlier plus 4 new):
* `test_the_list_builder_keeps_policy_length_passwords_and_merges_sorted_hash_files`: the built file finds a long common password, an NFKC-equivalent one and a breached one; short ones are left out; the app then refuses a listed password in `enforce`; nothing is echoed.
* `test_the_list_builder_refuses_an_unsorted_or_malformed_hash_file`.
* `test_the_timing_tool_interleaves_and_stops_on_throttling`.
* `test_the_timing_tool_gets_only_refusals_from_the_real_routes`: run against the real routes; the real password still works afterwards.

No application behaviour changed in this pass, so the batch-2 regression runs (SQLite 598 passed; PostgreSQL 205/248/248 passed) were not repeated.

### J.3 Status

Unchanged from I.3: **23 PASS, 14 PARTIAL, 0 FAIL, 10 N/A; no level claimed.** The checklist's Part 3 lists the decision and production step that closes each one. One new option is recorded there for 6.2.8 (decision 1, option B): stop normalising new passwords while still verifying existing NFKC hashes, so nobody is locked out. It needs approval and a small code change.


### J.4 Final implementation review (25 December 2026)

All three batches were reviewed again: the list builder, the timing tool, migration 0019, the notices, reset-code onboarding and the identity check. One defect was found and fixed. The list builder kept a leading byte-order mark (as Notepad writes) inside the first password of a plain list, so that password was never matched, and it refused an HIBP file that started with one. It now reads `utf-8-sig`. `test_the_list_builder_keeps_policy_length_passwords_and_merges_sorted_hash_files` now writes a BOM file whose first entry is kept, and it fails without the fix. ASVS test file: **32 passed**. No other defect was found.

Statuses are unchanged (**23 PASS, 14 PARTIAL, 0 FAIL, 10 N/A**). The lead has not signed decisions D1 to D9, and no production or staging access has been used, so none of steps P0 to P12 has been carried out.
