# MediBytes HMS: Security Audit Fixes, Summary

**Audit:** MEDIBYTES-SECURITY-AUDIT-2026-12-16 (24 findings)
**Branch:** `feat/admin-tabs` (PR #16 → `database`)
**Status:** All 24 findings are fixed or have a recorded decision. Nothing is committed yet.

## The result in one paragraph

Every finding in the audit was handled one at a time, each with its own tests and its own report. Most were written test-first: the test was shown failing on the old code for the real reason, then passing after the fix. The final full run of the SQLite suite gave **1742 passed, 0 failed, 60 skipped**. The 24 audit test files add about 450 new tests. No clinical rule, role permission or authentication check was weakened, and nothing was removed without asking.

## What is stronger now

### Access and sign-in
- **AUD-01** A crafted web path can no longer reach files outside the front-end folder.
- **AUD-02** A nurse can no longer sign a progress note by going around the role check.
- **AUD-07** Billing and audit data now need the right permission, not just a sign-in.
- **AUD-20** The sign-in throttle can no longer be bypassed by filling its table; locked accounts stay locked.

### Data safety and accuracy
- **AUD-08** A confirmed document can no longer be edited field by field.
- **AUD-09** Double-clicks and parallel requests no longer create duplicate clinical records (row locks on approve, order, tasks, referrals, transcription and ingest).
- **AUD-10** Lab alert rules read the sign of a result and decide only when certain; no more false flags from unclear values.
- **AUD-11** The clinical event window keeps every non-device event; only very old device readings are trimmed.
- **AUD-12** PDFs are capped at 50 pages; a longer one is read in part and forced to a human check, with a visible warning.
- **AUD-17** Recording consent now lands on the right visit.
- **AUD-18** Adding a credit pack is one atomic update, so concurrent top-ups cannot overwrite each other.
- **AUD-22** Reading the task list no longer writes to the database; the background job does the escalating.
- **AUD-23** The tariff read no longer commits someone else's pending work, and there is now a read-only report of orphaned encrypted files.

### Platform hardening
- **AUD-03** Slow routes no longer block the whole server.
- **AUD-04** Vulnerable dependencies upgraded (Python and front end).
- **AUD-05** Production refuses to start on SQLite unless the demo is explicitly declared.
- **AUD-06** Browser security headers (CSP, frame, referrer and more) on the backend and on Netlify, kept equal by a test.
- **AUD-13** A missing `MEDIBYTES_ENV` can no longer silently run a remote database as development.
- **AUD-14** Upload and request size limits (26 MB multipart, 4 MB other, 12 MB per file) plus field length limits.
- **AUD-16** Outside AI services (OpenAI, Hugging Face, MediBytes audio) are off in production until the hospital approves them, and every call leaves an audit record with no content.
- **AUD-19** API docs are hidden in production, and the container no longer runs as root. This was checked in a real container.

### What the user sees
- **AUD-15** Print and open failures now show a message instead of failing silently.
- **AUD-21** Raw internal error text no longer reaches the screen; known messages stay, anything unexpected gets a clear fixed message.
- **AUD-24** Signing out or an ended session clears the open patient, so the next person on a shared browser does not inherit it.

## Quality evidence

| Check | Result |
| --- | --- |
| Final full SQLite suite | **1742 passed, 0 failed**, 60 skipped |
| Audit test files | 24 files, one per finding, all passing |
| Front-end type check (`tsc`) | clean |
| Real-environment checks | AUD-15 in headless Chrome, AUD-19 in a real container |
| Scope discipline | one finding at a time; no clinical rule, permission or auth check weakened |
| Reports | 24 per-finding reports plus this summary |

## Decisions you made along the way

| Finding | Decision |
| --- | --- |
| AUD-05 | Refuse SQLite in production, with an explicit demo opt-in |
| AUD-07 | Lock the table-backed routes only |
| AUD-10 | Read the sign, decide only when certain |
| AUD-11 | Keep everything except old device readings, no cap |
| AUD-12 | 50-page cap, read the first pages, force a human check |
| AUD-16 | Gate in production and add an audit record |
| AUD-20 | Fix the eviction bypass only |
| AUD-23 | Small safe fixes only |
| AUD-24 | Leave Google Fonts, keep the Netlify demo mode |

## Suggested next steps

1. Review the diff and the 24 reports.
2. Run `npm ci` in `frontend/` and rebuild.
3. Set the two Railway variables if the demo should keep running.
4. Decide the open items above.
5. Run the PostgreSQL suite once the test database is available.
6. Then commit, when you say so.
