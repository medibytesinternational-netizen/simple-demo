# AUD-20 remediation report: sign-in throttle

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What the audit found (three behaviours)
1. After 5 failed attempts on a staff id, every browser that has no device cookie for that account is locked out for up to 15
   minutes, by anyone. This is the design (OWASP device-cookie protocol): the staff member's own trusted browser is not affected.
2. Flooding about 10,000 junk user names pushed a real lock out of the table (the oldest entry was dropped first), which removed
   the lock. A rate-limit bypass.
3. The counts live in one process and reset on restart. A documented `shortcut:`; correct for the single worker.

## Your decision
"Fix the eviction bypass only." Items 1 and 3 are unchanged.

## What changed
`backend/app/services/login_limits.py`, `_Counter.fail`: when the table is over its size limit, the oldest entry that is **not
locked** is dropped first (never the entry just counted). If every other entry is locked, the oldest lock is dropped so memory
stays bounded. The same code serves both counters (per user name, and per trusted browser). The limits, the cooldown doubling,
the 15-minute window, the table size (10,000) and the messages are unchanged. The module note now says so.

## Tests
- New `backend/tests/test_aud20_login_lock_eviction.py` (6 tests, with a small table of 6 so a flood is quick): a lock survives
  50 junk names (both `check` and `start` still refuse); the table stays bounded under a flood; it stays bounded even when every
  entry is locked and the newest lock is kept; a lock that has ended can be dropped; trusted browsers have the same protection;
  the limit, the 61-second retry time and the end of a lock are as before. With the old eviction put back (temporarily, then restored)
  the lock-survives and trusted-browser tests failed; the other four pass either way, and all six pass now.
- `test_phase2_auth.py` (the existing sign-in tests): 110 passed, 1 skipped.
- Full SQLite suite: **1727 passed, 60 skipped, 0 failed**. PostgreSQL not run (no SQL; the counters are in memory).

## Still true (not changed)
- Anyone can still lock new browsers out of a staff id for up to 15 minutes by failing 5 times; that is item 1, left as designed.
- Counts below the lock threshold (for example 2 failures on a name) can still be pushed out by a flood of 10,000 other names, so an
  attacker with that many requests can reset a partial count. A lock in force cannot be removed this way.
- The counters still reset when the server restarts and are not shared between workers. Do not run more than one worker until they are
  moved to a shared store (a new table, which you did not choose).
