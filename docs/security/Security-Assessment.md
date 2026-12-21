# MediBytes ARD — Security Assessment

Date: 2026-12-12 · Branch: `fix/medibytes-v1-transcription` · Scope: backend (FastAPI), frontend (React), config, dependencies.
Method: read-only code review and pattern search. Nothing was run against a live app; findings are not yet confirmed by tests.

Legend: ✅ covered · ⚠️ partial · ❌ missing

---

## 1. Executive summary

- **Target:** OWASP ASVS Level 3 (critical apps such as healthcare).
- **Verdict:** the app does **not** pass L3 today. It does not pass L1 either, because there is no authentication.
- **Root cause:** identity comes from the `X-User-Id` header, which the browser sets freely. Anyone can claim to be the Admin. Every later control (roles, approvals, audit) depends on that header.
- **Strengths:** role table with `require()` on most routes, ORM-parameterised SQL, HTML escaping in every server renderer, clinical approval gates, file integrity hashes, an audit table.

**Fix first:** real sign-in (OIDC + MFA + sessions) → patient-ownership check on every record fetched by ID → signer taken from the logged-in identity.

---

## 2. Security concepts the code already covers

| Area | What exists | Where |
|---|---|---|
| Access control (RBAC) | Action → roles table; `require(action)` returns 403 | `backend/app/services/identity.py` |
| Object-level access | `require_browsable_patient`; `_get_document` and `/events/{id}` check patient ownership | `identity.py`, `routes/documents.py:60`, `routes/meta.py:323` |
| System actor separation | Ingest routes accept only `X-System-Id`, never a person | `identity.py` |
| Audit logging | `AuditEntry` with action, entity, patient, before/after | `models.py:295` |
| Upload limits | Audio 25 MB; documents 12 MB; file names sanitised | `integrations/medibytes_transcription.py:13`, `routes/documents.py` |
| SQL injection | SQLAlchemy ORM, bound parameters | everywhere |
| XSS (server HTML) | `html.escape` in every renderer (notes, discharge, referral, progress, claims) | `services/*.py` |
| XSS (React) | No `dangerouslySetInnerHTML` | `frontend/src` |
| CORS | Explicit origin list | `main.py:38` |
| Data integrity | SHA-256 on stored files; approved events are superseded, not edited | `services/file_store.py:55` |
| Clinical safety | Consent, verified allergies and critical alerts block approval; human approves AI drafts | `services/approval/` |
| Multi-tenancy | `tenant_id` on rows; staff can be deactivated | `StaffUser` |
| Secrets in git | `.env` gitignored; only `.env.example` committed | `.gitignore` |

---

## 3. OWASP Top 10 (2025) mapping

| # | Category | Status | Evidence | Missing |
|---|---|---|---|---|
| A01 | Broken Access Control | ⚠️ | Role table, `require()`, some ownership checks | IDOR on drafts, tasks, alerts, referrals, discharge print, audit; `/demo/reset` and `/progress-notes/report` unguarded |
| A02 | Security Misconfiguration | ⚠️ | CORS origin list | CORS `*` methods/headers with credentials; no CSP/HSTS/X-Frame-Options/nosniff; iframe sandbox `allow-scripts allow-same-origin` (`EventBody.tsx:39`) |
| A03 | Software Supply Chain | ⚠️ | Lockfile and pinned requirements | `npm audit`: 2 issues (1 high) in `react-router` 6.0.0–7.18.2; no CI scanning, no SBOM |
| A04 | Cryptographic Failures | ⚠️ | SHA-256 file hashes, UUIDs | No encryption at rest (`bytea`); TLS not enforced; keys in plain env vars |
| A05 | Injection | ✅ mostly | ORM, `html.escape`, React escaping | Stored XSS via client-supplied upload content type; no prompt-injection guard for LLM |
| A06 | Insecure Design | ⚠️ | Approval gates, human-in-the-loop, credits | Client-trusted identity; no threat model; no rate limits |
| A07 | Authentication Failures | ❌ | — | No passwords, sessions, tokens, MFA; fixed system ID |
| A08 | Data Integrity Failures | ⚠️ | File hash check, supersede chain | `approved_by` from request body (`drafts.py:141`); unsigned FHIR ingest |
| A09 | Logging & Alerting | ⚠️ | `AuditEntry` | Name only (no user ID/IP/request ID); editable; readable by all; no alerting |
| A10 | Exceptional Conditions | ⚠️ | Isolated background failures | `ValueError` handler returns raw text (`main.py:66`); 12 broad `except Exception` |

---

## 4. Route-by-route findings

95 routes in 20 files reviewed. 91 have a permission check, but all checks trust the client header.

### Critical
1. **Identity spoofing (all routes).** `X-User-Id: u_meera` = Admin; `X-System-Id: sys_hms` = system. `main.py:55`, `identity.py`.
2. **`POST /api/demo/reset` has no role check** — any user wipes and re-seeds the database. `routes/hospital.py:340`.
3. **Stored XSS via upload.** Upload saves the client `content_type`; `/documents/{id}/image` and `/file` serve it back. `text/html` runs script on the API origin. `routes/documents.py:124`, `:197`.

### High — IDOR (no patient-ownership check)
| Route | File |
|---|---|
| `GET/PATCH /drafts/{id}`, `/approve`, `/verify-allergy`, `/reject`, `/accept-tasks` | `routes/drafts.py` |
| `GET /discharge/{draft_id}/print` | `routes/discharge.py:58` |
| `POST /alerts/{id}/acknowledge`, `/dismiss` | `routes/alerts.py:113` |
| `POST /referrals/{id}/acknowledge`, `/complete` | `routes/referrals.py:78` |
| `/tasks/{id}/*` (6 routes) | `routes/tasks.py:106` |
| `GET /audit?patient_id=`, `GET /audit/{entity_id}` (also no role check) | `routes/hospital.py:297` |

Pattern to copy: `_get_document` in `routes/documents.py:60`.

### High — audit integrity
4. Signer name from request body (`body.approved_by`, `drafts.py:141`); accept-tasks sends `actor` from client (`DraftReview.tsx:164`).
5. `POST /progress-notes/report` has no `require()` yet creates an "approved" event. `routes/progress_notes.py:50`.
6. `AuditEntry` stores display name only; not append-only or hash-chained.

### Medium
7. Hospital-level reads open to every role: `/hospital/dashboard`, `/patients`, `/users`, `/credits`, `/integrations/status`.
8. CORS `allow_methods/headers=["*"]` with `allow_credentials=True`.
9. Raw exception text returned to clients (`main.py:66`).
10. No rate limiting on LLM / credit-spending routes (`/notes/generate`, `/intake/*`, `/*/explain`).

---

## 5. Gaps by user flow

| # | Flow | Security gaps |
|---|---|---|
| 1 | Sign in / choose role | No login; "Sign in as" dropdown (`Chrome.tsx:46`) stored in `localStorage`; no MFA, logout, idle timeout, lockout |
| 2 | Navigate pages | All page routes open to all roles; `useCan()` hides buttons only; nurse can read `/audit`, `/revenue`, `/dashboard` |
| 3 | Open a patient | Any user opens any patient; no care-team link; no break-glass; reads not audited |
| 4 | Register patient / intake | Audio consent is a client checkbox; PHI sent to third-party LLM/transcription without de-identification; prompt injection via uploads |
| 5 | Dictate → AI draft → sign | Signer name from client; no re-auth/PIN at signing; drafts approvable across patients |
| 6 | Upload / confirm documents | Client content type served back (XSS); no magic-byte check or malware scan; weakened iframe sandbox |
| 7 | Tasks, alerts, referrals | Cross-patient IDOR; no check the assignee is the one acting |
| 8 | Medication, ICU readings | Admin-only perms are meaningless without auth; no two-person check for high-risk drugs; no re-auth |
| 9 | Discharge / print | No ownership check on print; no `Cache-Control: no-store` |
| 10 | Revenue / claims | Readable by all roles; no rate limit on LLM "explain" |
| 11 | Audit page | Any role reads any trail; no user ID/IP; editable; no alerting |
| 12 | Demo reset / ingest | Reset open to all; fixed system ID; unsigned FHIR |

**Cross-cutting:** no TLS/HSTS/CSP, no encryption at rest, no rate limiting, secrets in `.env`, 1 high npm vulnerability, raw error text.

---

## 6. Study syllabus — concepts for top-level security (ASVS 5.0 + extras)

| # | Area (ASVS chapter) | Status | Concepts to study |
|---|---|---|---|
| 1 | Authentication (V6) | ❌ | Argon2id/bcrypt hashing; MFA (TOTP, WebAuthn/passkeys); OIDC/SAML SSO; brute-force protection; recovery flows; step-up re-auth |
| 2 | Session management (V7) | ❌ | Cookie flags `HttpOnly`/`Secure`/`SameSite`; idle and absolute timeouts; revocation; session fixation; why not `localStorage` |
| 3 | Tokens, OAuth, OIDC (V9, V10) | ❌ | JWT validation (`alg`, `exp`, `aud`); OAuth 2.1 + PKCE; refresh rotation; mTLS / client credentials for services |
| 4 | Authorization (V8) | ⚠️ | RBAC/ABAC/ReBAC; deny by default; least privilege; IDOR/BOLA; separation of duties; break-glass; PostgreSQL row-level security |
| 5 | Validation & business logic (V2) | ⚠️ | Server-side schemas; allowlists; workflow bypass; replay; race conditions; mass assignment |
| 6 | Encoding & injection (V1) | ✅ | SQL/command/template injection; XSS types; contextual encoding; DOMPurify; unsafe deserialisation |
| 7 | Web frontend (V3) | ⚠️ | CSP, Trusted Types; `frame-ancestors`; iframe sandbox; CORS; CSRF; SRI; Referrer-/Permissions-Policy |
| 8 | API security (V4) | ⚠️ | OWASP API Top 10; rate limits and quotas; size/pagination limits; safe errors |
| 9 | File handling (V5) | ⚠️ | Magic-byte type checks; `Content-Disposition`, `nosniff`; separate download domain; malware scan; zip bombs; polyglots; path traversal |
| 10 | Cryptography (V11) | ⚠️ | AES-GCM vs RSA/ECC; hash vs encrypt vs sign; KMS/HSM; key rotation; envelope and field-level encryption; `pgcrypto`; CSPRNG |
| 11 | Secure communication (V12) | ❌ | TLS 1.2/1.3; HSTS preload; certificate management; internal mTLS; `sslmode=verify-full` |
| 12 | Configuration & secrets (V13) | ⚠️ | Vaults (HashiCorp, AWS Secrets Manager); hardening; hide docs/debug in prod; least-privilege DB users |
| 13 | Data protection & privacy (V14) | ❌ | PHI/PII classification; minimisation; retention/deletion; masking in logs/UI; encrypted tested backups; `no-store` |
| 14 | Logging & errors (V16) | ⚠️ | Log auth events, denials, PHI reads; tamper-evident logs (append-only, hash chain, WORM); SIEM and alerting; safe error messages |
| 15 | Secure architecture (V15) | ⚠️ | STRIDE threat modelling; trust boundaries; secure SDLC; defence in depth; fail-safe defaults |
| 16 | Supply chain & DevSecOps | ⚠️ | `npm audit`, `pip-audit`, Dependabot; SBOM (CycloneDX); SAST (Semgrep, Bandit); DAST (ZAP); secret scanning (gitleaks); Trivy/Checkov |
| 17 | AI/LLM security (OWASP LLM Top 10) | ❌ | Direct/indirect prompt injection; output validation; PHI to third-party LLMs (consent, DPA, de-identification); cost/abuse limits |
| 18 | Infrastructure & operations | — | Network segmentation; WAF; DDoS; cloud IAM; DB hardening; incident response; breach notification; DR (RPO/RTO); pentests; bug bounty |
| 19 | Healthcare compliance | ⚠️ | India: DPDP Act 2023, ABDM/ABHA, IT Act SPDI rules; HIPAA / GDPR if applicable; ISO 27001 / 27799; SMART on FHIR; consent management |

**Study order:** 1–3 → 4 → 7 and 9 → 14 → 10–12 → 17 and 19 → 15, 16, 18.
**References:** OWASP ASVS 5.0 (checklist) and the OWASP Cheat Sheet Series.

---

## 7. Remediation plan

### Quick wins (under an hour each)
1. `npm audit fix` for `react-router` (check the version `--force` would install).
2. Remove `allow-same-origin` from the iframe sandbox (`EventBody.tsx:39`).
3. Allowlist served upload types; add `nosniff` and `Content-Disposition`.
4. Use `acting_name()` instead of `body.approved_by` and client `actor`.
5. Add `require()` to `/demo/reset` (or remove outside dev), `/progress-notes/report`, `/audit`.

### Core work
6. OIDC + MFA + server sessions; middleware takes the user from the verified token and ignores `X-User-Id`. Secret or mTLS for the system actor.
7. One shared fetch-by-ID helper that checks patient ownership; use it in drafts, alerts, referrals, tasks, discharge print.
8. Audit rows store user ID, IP, request ID; append-only with hash chain; log PHI reads.
9. Security headers (CSP, HSTS, X-Frame-Options, Referrer-Policy); tighten CORS; TLS everywhere.
10. Encryption at rest for PHI and files; secrets to a vault.
11. Rate limiting per user/tenant on LLM and credit routes.
12. Generic error responses; review broad `except Exception`.
13. Prompt-injection defences and PHI de-identification before LLM calls.
14. CI: `pip-audit`, `npm audit`, Semgrep/Bandit, gitleaks, ZAP; SBOM.

---

## 8. Limits of this review

- Read-only pattern search plus targeted reading; not every line was read.
- Not checked: service layer below routes in depth, every frontend component, `pip-audit`, infrastructure/deployment, whether request `encounter_id` matches the open patient.
- No finding has been reproduced with a test yet.
- Healthcare law requirements depend on deployment region; confirm with a compliance advisor.
