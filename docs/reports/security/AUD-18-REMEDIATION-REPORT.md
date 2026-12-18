# AUD-18 remediation report: credit pack purchase can overwrite a concurrent charge

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
Spending credits is one atomic statement (`balance = balance - units`), but buying a pack did `account.balance += size` on an
account object read a moment earlier. The database was then given the old balance plus the pack, as a fixed number. A charge
that committed between the read and the write was wiped. Reproduced with a forced race: balance 5000, a 2-credit charge commits
right after the pack request reads the account, then +5000 gives 10000 (correct: 9998). The ledger would still show the charge.
It is an Admin-only action and the window is small, as the audit said.

## What changed
- `repositories/credits.py`: new `CreditRepository.add(units)`, one statement:
  `UPDATE ... SET pack_size = pack_size + :n, balance = balance + :n` (same hospital filter and cache refresh as `spend`).
- `services/credits.py::add_pack` calls it instead of changing the object. The pack sizes, the refusal of an unknown size,
  the 403 for non-Admins and the status it returns are unchanged. `reset` (the demo reset) still sets absolute values; it is
  not a concurrent operation.

## Tests
- New `backend/tests/test_aud18_credit_pack.py` (5 tests): the forced race (a charge lands right after the pack request reads
  the balance; both the balance and the pack size must be right), the returned status, charge plus pack add up, unknown pack size
  still 400, only the Admin may buy (403 for the Senior). The race test failed before the change (10000 instead of 9998) and passes now.
- Full SQLite suite: **1715 passed, 60 skipped, 0 failed**.
- PostgreSQL not run. The new statement is the same shape as the existing `spend` statement, which is used on PostgreSQL; I did
  not run this one there.

## Not changed
- The Admin-only rule and the pack sizes are as before. `reset` is unchanged.
