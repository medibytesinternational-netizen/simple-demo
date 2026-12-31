# MediBytes – ASVS 5.0 Outstanding Decision Register

| | |
|---|---|
| Date | 31 December 2026 |
| Companion to | `MediBytes_ASVS_5_Reassessment_v2.md` (same folder) |
| Code state | Branch `feat/audit-improvements`, commit `37aa2c7` plus uncommitted local changes |

**Read this first.** No decision below has been taken. Some earlier decisions were communicated but are unsigned; they are marked as such. Every default shown is what the code does today. Nothing here was decided by the development team on anyone's behalf.

---

## Clinical lead

| ID | Decision required | Why it matters (ASVS) | Safe options | Current default | Remaining after approval |
|---|---|---|---|---|---|
| D-CL-01 (D-AZ-01) | Enforce care-team (patient-level) access, or sign a time-limited risk acceptance | Any signed-in staff member can open any patient (V8.2.2). The largest remaining risk | (a) Enforce with break-glass; (b) pilot in log mode first (D-AZ-01a: length); (c) signed risk acceptance with review date | Not built. `CARE_TEAM_MODE=off`; `log` only records | Build enforcement in `policy.decide_patient`, filter `/api/patients`, role × relationship tests, enable per pilot plan |
| D-CL-01 (D-AZ-02) | Name the authoritative care-team assignment source | Enforcement without real assignments would deny care or allow everyone | Hospital roster feed; HMS admission/encounter assignment; manual assignment by ward lead | None. Assignment table exists, no feed | Build the import or entry route; stale-feed behaviour per D-AZ-01b |
| D-CL-01 (D-AZ-03) | What happens when staff open a patient outside their team | Decides deny vs break-glass vs log | Deny with break-glass; allow and alert; allow and log | n/a (not enforced) | Implement the chosen behaviour |
| D-CL-01 (D-AZ-04) | Whether and how Admin may read clinical records | Field-level rules (V8.1.2, V8.2.3) | No clinical access; read-only; break-glass only | Admin role can open patients like other roles | Field rules and tests per decision |
| D-CL-02 | Approve the idle timeout and the break-glass window | Adaptive controls (V8.2.4, V8.1.4) | Keep 30 min / 60 min, or set other values | 30 min idle (PROVISIONAL), 60 min break-glass (PROVISIONAL) | Set the values; update `Authorization_Rules.md` |
| D-CL-03 (D-AZ-14) | Switch on password re-entry for clinical signing (discharge, medicine orders) | V8.2.4 | On; off (documented acceptance) | Built, `REAUTH_CLINICAL_SIGNING=off` | Set the switch; communicate the workflow change |

Communicated earlier, unsigned (30 Dec): D-AZ-09 read table without retention; D-AZ-15 Admin review of break-glass within 24 h; D-AZ-13 no two-person rule; break-glass frequency alert 3 in 24 h, log only, off; D-AZ-16 task assignment by user id; AZ-01 deferred. These should be signed.

## Hospital

| ID | Decision required | Why it matters | Safe options | Current default | Remaining after approval |
|---|---|---|---|---|---|
| D-H-01 | Supply the hospital's context words (hospital name, wards, departments, system names) | V6.1.2, V6.2.11 | A word list | Empty; production start-up warns | Set `PASSWORD_CONTEXT_WORDS`; record in README |
| D-H-02 | Approve security-notice wording and the sign-in-after-failures threshold | V6.3.5, V6.3.7 | Approve as is, or revise | Wording and "3 failures in the current run" PROVISIONAL | Update text in `user_notices.py`; tests |
| D-H-03 | Approve an identity-proofing procedure for authenticator resets | V6.4.4 | e.g. badge seen in person; video call with ID; line manager confirmation | Free-text note, required in production | Turn the note into a structured choice; tests |
| D-H-04 | Policy on IP address and device data | V6.3.5, V8.2.4 (unusual location/device) | Keep not storing (current); store with a retention period | Not stored (Phase 2 decision) | Only if changed: build collection, retention, privacy notice |

## Technical lead / security policy

| ID | Decision required | Why it matters | Safe options | Current default | Remaining after approval |
|---|---|---|---|---|---|
| D-TL-01 (D1) | NFKC password normalisation | V6.2.8 | Accept as documented deviation; or migrate (re-set affected passwords) | NFKC on | Record acceptance, or plan migration with re-enrolment |
| D-TL-02 | When to stop accepting legacy 80-bit backup codes | V6.5.2 | After staff regenerate codes, set `LEGACY_BACKUP_CODES_ACCEPTED=0` (optionally require it in production) | Accepted; production warns | Set the switch; optionally make production refuse |
| D-TL-03 | TOTP previous-step window | V6.5.5 | Keep (approved roadmap decision); or `TOTP_ACCEPT_PREVIOUS_STEP=0` | Previous step accepted (~60 s); production warns | Set the switch |
| D-TL-04 | Admin step-up scope | V8.4.2 | Step-up on all Admin writes and audit export; or document acceptance | Step-up only on account management, demo reset, credits | Add `require_recent_password` to chosen routes; tests |
| D-TL-05 | Production onboarding and demo starter staff | V6.3.2 | Build a provisioning command, then skip or deactivate starters in production | Starters seeded active on PostgreSQL; no provisioning command | Build the command (needs real staff list); change the seed; tests |
| D-TL-06 | Start production in MFA enforce or keep the ≤14-day log stage | V6.3.3 | Enforce from day one; log stage with fixed deadline | Production allows log ≤ 14 days, then enforce | Set `MFA_MODE` accordingly |
| D-TL-07 | Approve throttle, alert and session-age values | V6.1.1, V8.1.4 | Keep current values or set others | 5 failures/15 min, cooldown 60 s doubling to 15 min, alerts log only, 8 h sessions (all PROVISIONAL) | Set values; update the document |
| D-TL-08 | Extend strict request fields to clinical models | V8.2.3 | Audit every client payload (frontend, HMS integration), then add `extra="forbid"` per model | Strict on 15 security and admin models only | Payload audit; per-model change with tests |
| D-TL-09 | Migration 0022 downgrade fix | Rollback safety | Edit `downgrade()` as for 0024 (recommended); or document the manual step | Unchanged; downgrade fails safely if rows exist | Implement with a regression test |
| D-TL-10 | Production start without the licensed list | V6.2.4, V6.2.12 | Wait for the list (recommended); or an explicit, signed, time-limited exception | Production refuses to start without it | None if waiting; otherwise a deliberate, reviewed code change |

## Licensing provider

| ID | Decision required | Why it matters | Safe options | Current default | Remaining after approval |
|---|---|---|---|---|---|
| D-L-01 | Supply an approved, licensed common and breached password list (and a refresh period) | V6.2.4, V6.2.12; production cannot start without it | Licensed HIBP-format download; vendor list | None ships; none was downloaded or invented | Build with `python -m app.build_password_list`; deploy; set refresh |

## Production infrastructure administrator

Checks P-01 to P-10 in Section 8 of the reassessment. None has been done. They need someone with authorized access to the deployed host, database and edge.

---

## Update: decisions received on 31 December 2026

Communicated on 31 December 2026. Each still needs the owner's signature. Items not listed here remain open.

| ID | Decision | Status in the code |
|---|---|---|
| D-CL-01 (D-AZ-01) | Option B: pilot care-team access in log mode first | Log mode exists; not switched on until an assignment source exists. Pilot length (D-AZ-01a) still open |
| D-CL-01 (D-AZ-02) | Option B: HMS admission/encounter data | **Blocked.** The HMS link sends no admissions or staff today. Needs the HMS feed format and a staff-to-account mapping |
| D-CL-01 (D-AZ-03) | Option B: allow and alert an Admin | **Blocked** on D-AZ-02 |
| D-CL-01 (D-AZ-04) | Admin may read clinical records from the patient's profile | Already the behaviour; documented |
| D-CL-02 | Option A: idle 30 min, break-glass 60 min | Already the defaults; marked decided |
| D-CL-03 (D-AZ-14) | Option B: re-entry for clinical signing stays off | Already off; risk accepted |
| D-TL-01 | Option A: NFKC accepted as a deviation | No change |
| D-TL-02 | Legacy backup codes stay accepted | No change |
| D-TL-03 | Option A: previous TOTP step stays | No change |
| D-TL-04 | Option B: Admin step-up scope unchanged | No change |
| D-TL-07 | Throttle and session values approved | Marked decided; alert thresholds stay PROVISIONAL |

Skipped for later: D-H-01 to D-H-04 (except as above), D-TL-05, D-TL-06, D-TL-08, D-TL-09, D-TL-10, D-L-01.
