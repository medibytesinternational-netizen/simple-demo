# MediBytes: ASVS V6 lead-approval checklist and production runbook

| | |
|---|---|
| Date | 25 December 2026 |
| Applies to | `feat/audit-improvements` working tree (remediation batches 1–3, uncommitted) and the audit `MediBytes_OWASP_ASVS_V6_Authentication_Compliance_Audit.md`, sections H–J |
| Current status | 47 requirements: 23 PASS, 14 PARTIAL, 0 FAIL, 10 N/A. **No ASVS level claimed.** |
| Purpose | Every PARTIAL now waits on a decision below, a production action, or both. This document lists exactly what to decide, what to set, and what evidence closes each one. |

The recommendations are proposals for the technical lead and the hospital. **Nothing here has been approved.** No setting has been changed in any deployment.

---

## Part 1. Lead-approval checklist (nine decisions)

Tick one option per decision, sign, and return. Each decision maps to one setting; the code and tests for every option already exist.

### D1. Password normalisation (NFKC): ASVS 6.2.8 (L1)

| | |
|---|---|
| Question | Passwords are NFKC-normalised before hashing. ASVS 6.2.8 asks for the password "exactly as received". Keep it? |
| Option A | Keep NFKC and record it as a deliberate deviation aligned with NIST SP 800-63B-4. Usability: the same password works on any keyboard. **6.2.8 stays PARTIAL** unless the assessor accepts the documented deviation. |
| Option B | Stop normalising new passwords, and verify existing hashes both ways (raw first, then NFKC) with a re-hash to raw at the next sign-in, so **nobody is locked out**. Strict ASVS; 6.2.8 can become PASS. Risk: a non-ASCII password typed in a different Unicode form on another device may not match (rare for Latin-keyboard staff). Needs a small code change and tests after approval. |
| Recommendation | **B** if the goal is strict ASVS PASS; A if cross-keyboard usability matters more. |
| Setting / action | A: none (documentation). B: code change, then deploy; `app.build_password_list` must then hash list entries raw too, and the list is rebuilt. |
| Evidence for PASS | B: test that the stored hash is of the raw password, and that a legacy NFKC hash still signs in and is re-hashed. A: the assessor's written acceptance of the deviation. |

☐ A  ☐ B  Signed: ________________

### D2. TOTP previous time step: ASVS 6.5.5 (L2)

| | |
|---|---|
| Question | Accept the previous 30-second step (a code can be accepted for up to about 60 s), or the current step only? |
| Option A | Keep (`TOTP_ACCEPT_PREVIOUS_STEP=1`): fewer failures from phone clock drift. 6.5.5 stays PARTIAL unless the assessor accepts the deviation. |
| Option B | Current step only (`TOTP_ACCEPT_PREVIOUS_STEP=0`): strict 30 s. Some sign-ins near a step boundary fail and are retyped. |
| Recommendation | **B**, with phones on automatic time; watch `mfa_failed` events for two weeks after the change. |
| Evidence for PASS | Production configuration shows `TOTP_ACCEPT_PREVIOUS_STEP=0`; `test_the_previous_step_can_be_switched_off` passes in CI. |

☐ A  ☐ B  Signed: ________________

### D3. MFA for every role, and dates: ASVS 6.3.3, 6.3.4 (L2)

| | |
|---|---|
| Recommendation | All four roles: `MFA_REQUIRED_ROLES=doctor,senior_doctor,junior_doctor,nurse`. `MFA_MODE=log` for one to two weeks (staff enrol and nobody is blocked), then `MFA_MODE=enforce`, Admin (`doctor`) first. |
| Security impact | Ends password-only access. Without it, Level 2 cannot be claimed. Any role left out needs a written rationale and leaves 6.3.3 PARTIAL. |
| Needs | `MFA_ENCRYPTION_KEY` (base64 of 32 random bytes) in the secret manager, backed up; enrolment support at each ward; the recovery path (backup codes, Admin reset) briefed. |
| Dates | Log mode from: ________  Enforce for Admin: ________  Enforce for all: ________ |
| Evidence for PASS | Production start-up log has no `MFA_MODE` / `MFA_REQUIRED_ROLES` warning; a sign-in by one account of each role asks for the second step. |

☐ Approved as recommended  ☐ Changed (attach)  Signed: ________________

### D4. Common and breached password lists: ASVS 6.2.4 (L1), 6.2.12 (L2)

| | |
|---|---|
| Question | Which lists, under what licence, and from when are matches refused? |
| Recommendation | (1) A common-password list of at least the top passwords (ASVS: top 3000 matching the policy) from a source whose licence the hospital has confirmed. (2) The Have I Been Pwned "Pwned Passwords" offline SHA-1 download, terms confirmed by the hospital. Both are used offline: no password or hash leaves the server. |
| Build | `python -m app.build_password_list /data/password-list.txt --plain common.txt --sha1 pwned-passwords-sha1-ordered-by-hash.txt`. It keeps only common passwords of 15+ characters (NFKC first), merges and sorts, and refuses an unsorted or malformed hash file. |
| Setting | `BREACHED_PASSWORDS_FILE=/data/password-list.txt`, `BREACHED_PASSWORDS_MODE=enforce` from: ________ |
| Security impact | New passwords in either list are refused; existing passwords are not affected. If the file becomes unreadable, new passwords are refused until it is fixed (fail closed). |
| Evidence for PASS | The source and licence record; the start-up log has no breached-screening warning; setting a password known to be in the list is refused on the deployed host. |

Common list source: ________  Licence confirmed by: ________  ☐ Approved  Signed: ________________

### D5. Hospital context words: ASVS 6.1.2 (L2)

| | |
|---|---|
| Recommendation | Hospital name and abbreviations, group or trust name, city, ward and department names, and local system names, comma separated in `PASSWORD_CONTEXT_WORDS`. The product name and each person's own id and name are already checked. |
| Security impact | New passwords made mostly of these words are refused; a long passphrase containing one is still accepted. |
| Evidence for PASS | The approved list recorded in the README or deployment notes; production configuration shows the setting; a password made of two hospital words is refused on the deployed host. |

Words: __________________________________  Signed: ________________

### D6. Onboarding and operator-set passwords: ASVS 6.4.1 (L1), 6.4.6 (L3)

| | |
|---|---|
| Recommendation | Onboard everyone with a one-time reset code (Admin in the app, or `python -m app.issue_reset_code <user_id>`); set `SET_PASSWORD_BOOTSTRAP_ONLY=1`, so `set_password` only sets the first Admin while nobody has a password. |
| Security impact | No operator or Admin ever chooses or knows a staff password. |
| Evidence for PASS | Production configuration shows the setting; `python -m app.set_password <someone>` on the deployed host is refused before asking for a password; a new starter's `password_reset_code_issued` and `password_reset` audit entries. |

☐ Approved  Signed: ________________

### D7. Identity proofing for a lost second factor: ASVS 6.4.4 (L2)

| | |
|---|---|
| Recommendation | A written procedure: in person with the hospital photo ID badge checked by the Admin; for remote staff, a video call with their line manager confirming. The Admin types how it was checked (never the ID number). Then `MFA_RESET_REQUIRES_IDENTITY_CHECK=1`. |
| Security impact | A reset cannot happen without a recorded identity check; an attacker phoning an Admin is stopped by the procedure. |
| Evidence for PASS | The approved procedure; production configuration; one walk-through with its `mfa_reset` audit entry showing `identity_check`. |

Procedure document ref: ________  ☐ Approved  Signed: ________________

### D8. User notifications: ASVS 6.3.5, 6.3.7 (L3)

| | |
|---|---|
| Recommendation | In-app only, as built (no email or SMS, so no outbound call). Approve the events (password changed or reset, reset code issued, authenticator set up or reset, new backup codes, passkey added, removed or blocked, failed sign-ins on the account, right password with wrong second step) and the wording in `backend/app/services/user_notices.py`. Then `USER_NOTICES=on`. |
| Security impact | Staff learn of account takeover attempts and of changes they did not make, and are told to inform an Admin. No address or browser detail is shown (none is stored, an approved decision). |
| Evidence for PASS | Production configuration; verification step P12 below. |

☐ Events approved  ☐ Wording approved (changes attached)  Signed: ________________

### D9. Older backup codes: ASVS 6.5.2 (L2)

| | |
|---|---|
| Recommendation | Announce, then after 30 days set `LEGACY_BACKUP_CODES_ACCEPTED=0`. Anyone who relies on backup codes makes new ones under "Your sign-in → New backup codes" before then; afterwards a lost phone is handled by an Admin reset. |
| Security impact | All usable backup codes then have 120 bits, which allows the plain SHA-256 storage. |
| Evidence for PASS | Production configuration after the date; `test_older_backup_codes_can_be_refused_while_new_ones_still_work` passes in CI. |

Refusal date: ________  Signed: ________________

---

## Part 2. Production runbook

Run in this order. Steps P1–P2 need database owner access; the rest are deployment settings and checks. Keep the evidence named in each step: it is what turns each PARTIAL into PASS.

| # | Step | Command or action | Evidence to keep |
|---|---|---|---|
| P0 | Review and merge | Commit the remediation, let PR #17 CI pass, merge, deploy the build | CI run id |
| P1 | Migration 0019 | Back up the database; deploy (the app migrates at start-up with `MIGRATION_DATABASE_URL`), or run Alembic to head as the owner | `SELECT version_num FROM alembic_version` = `0019_user_notices`; `SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='user_notices'` = `t, t` |
| P2 | Re-provision the app login | `python -m app.provision_db_role medibytes_app` (with `MIGRATION_DATABASE_URL` set to a login that can create roles) | `SELECT has_table_privilege('medibytes_app','user_notices','INSERT'), has_table_privilege('medibytes_app','user_notices','DELETE')` = `t, f`; the app starts (it refuses an unsafe login) |
| P3 | MFA (D3) | Set `MFA_ENCRYPTION_KEY`, `MFA_REQUIRED_ROLES` (all four), `MFA_MODE=log`, later `enforce` | Start-up log without MFA warnings; one sign-in per role asks for the second step |
| P4 | Password list (D4, D5) | Build with `app.build_password_list`, place the file, set `BREACHED_PASSWORDS_FILE`, `BREACHED_PASSWORDS_MODE=enforce`, `PASSWORD_CONTEXT_WORDS` | Start-up log without the screening warning; a listed password and a context-word password are refused when set |
| P5 | Decision switches (D2, D6, D7, D9) | `TOTP_ACCEPT_PREVIOUS_STEP`, `SET_PASSWORD_BOOTSTRAP_ONLY`, `MFA_RESET_REQUIRES_IDENTITY_CHECK`, `LEGACY_BACKUP_CODES_ACCEPTED` as approved | A configuration export (names and values, no secrets) |
| P6 | Demo sign-in unavailable | Confirm `LOCAL_DEMO_LOGIN` is not set. From outside: `curl -s https://HOST/api/auth/demo` → `{"enabled":false}`; `curl -s -o /dev/null -w "%{http_code}" -X POST https://HOST/api/auth/demo -H "Content-Type: application/json" -H "X-Requested-With: MediBytes" -d '{"role":"admin"}'` → `403` | Both outputs, with date and host |
| P7 | Timing (6.3.8) | On a production-like staging copy with the sign-in throttle raised for the run: `python tools/measure_auth_timing.py https://STAGING --known-user <test account> --samples 200`, three runs | The three tables. Pass criterion to agree with the assessor: no consistent known-versus-unknown median difference larger than the run-to-run variation, with overlapping p10–p90 ranges |
| P8 | Browser checks (6.2.6, 6.2.7) | On a ward computer, in each supported browser: password fields masked; paste works; the password manager offers to save and fill; nothing blocks either | Screenshots |
| P9 | Clock (6.5.8) | Confirm the host syncs time (platform documentation or `timedatectl`); compare server time (the `Date` header) with a trusted time source | Offset under one second, recorded |
| P10 | Identity check (6.4.4, D7) | One recovery walk-through following the approved procedure | The `mfa_reset` audit entry with `identity_check` |
| P11 | HTTPS, cookies, passkeys | Confirm the hostname; set `WEBAUTHN_RP_ID`, `WEBAUTHN_ORIGINS`, `PASSKEYS_ENABLED=1`; `curl -sI https://HOST/` shows `Strict-Transport-Security`; after sign-in the cookie is `__Host-mb_session` with `Secure; HttpOnly; SameSite=Strict`; register a security key and sign in with it | Header output, cookie screenshot, passkey sign-in |
| P12 | Notifications (D8) | `USER_NOTICES=on`. With two test accounts: change A's password → A sees "Your password was changed"; B sees nothing and gets 404 dismissing A's notice; three wrong passwords for A → one notice with count 3; A dismisses it | Screenshots and the API responses |

## Part 3. What closes each requirement

| Req. | Closes after |
|---|---|
| 6.1.2 | D5 + P4 |
| 6.2.4 | D4 + P4 |
| 6.2.8 | D1 (option B and its code change, or the assessor accepting option A) |
| 6.2.12 | D4 + P4 |
| 6.3.3 | D3 + P3 (enforce, all roles) |
| 6.3.4 | P3 + P6 |
| 6.3.5 | D8 + P12 |
| 6.3.7 | D8 + P12 |
| 6.3.8 | P7 |
| 6.4.1 | D6 + P5 |
| 6.4.4 | D7 + P5 + P10 |
| 6.4.6 | D6 + P5 |
| 6.5.2 | D9 + P5 (after the refusal date) |
| 6.5.5 | D2 (option B) + P5, or the assessor accepting option A |

Already PASS but listed in the original manual checks, to confirm in production: 6.2.6 and 6.2.7 (P8), 6.5.8 (P9), passkey and cookie behaviour (P11).
