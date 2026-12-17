# AUD-07 remediation report: who can see billing and audit data

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## Decision (from the user, this session)
The audit marked AUD-07 "needs lead approval" because it is a permission change. **Chosen: the table-backed parts only.**
No permission was added or invented: both changes apply rows the permission table already has
(`revenue_work` = Admin; `view_audit` = Admin).

## What was wrong
1. `GET /revenue/claim-prep`, `GET /revenue/claim-prep/pack.html` and `GET /revenue/leakage` had no role check. Any signed-in
   Senior, Junior or Nurse could read billing totals, unbilled items and the claim pack. Only the Admin has billing pages.
2. `GET /dashboard` and `GET /hospital/dashboard` (allowed for Admin and Senior) returned `recent_audit`, the latest audit
   entries, which can include before/after note text. The table gives audit entries to the Admin only. No screen shows
   that field.

## What changed
- `backend/app/routes/revenue.py`: the three GET routes now require `revenue_work` (same dependency their POST siblings use).
- `backend/app/routes/hospital.py`: new helper `_recent_audit`. It returns the entries only to a user holding `view_audit`; everyone else gets `[]` (the query is not even run). Both dashboards use it. The Senior keeps the dashboard and everything else on it.
- `README.md`: the route list now says billing routes, reads included, are Admin only.
- Tests that read billing as the default Senior now act as the Admin, as the table intends: `test_f12_claims.py`, `test_f13_leakage.py`, `test_fix23_ocr_and_preauth.py`, `test_phase3_patient_access.py` (claim-prep case only). Their assertions are unchanged.

## Results by role (billing GETs)
| Role | Before | After |
|---|---|---|
| Admin | 200 | 200 |
| Senior, Junior, Nurse | 200 | 403 |
| Not signed in | 401 | 401 |

## Tests
- New `backend/tests/test_aud07_billing_audit_access.py` (18 tests): Admin reads billing; Senior, Junior, Nurse get 403 on all three routes; not signed in is refused; Admin dashboards still list recent audit; the Senior's dashboards carry `[]`; the Senior's dashboard is otherwise identical to the Admin's. 11 failed before the change, 18 pass now.
- Every test file that touches billing or the dashboards (16 files): first run 573 passed, 48 failed (all the old tests that read billing as the Senior); after updating them to act as the Admin: the four edited files plus the new one give 172 passed, 1 skipped, 0 failed. The other 11 files passed in the first run.
- Full SQLite suite and PostgreSQL suites not re-run.

## Left open (needs your decision, as agreed)
These four have no role check, and the permission table does not say who should read them:
| Route | What it returns | Who uses it in the UI |
|---|---|---|
| `GET /users` | staff list and the acting user | every screen (task assignee lists), so locking it would break the app |
| `GET /credits` | credit balance and ledger | Admin credits page; the ledger may name staff and charges |
| `GET /integrations/status` | outbox status of messages to the hospital system | Admin tabs (likely) |
| `GET /alerts/quality` | hospital-wide alert dismissal statistics | Admin insight (likely) |
The likely candidates for `view_insights` (Admin) are the last three. I did not check each screen, so I did not change them.

## Other notes
- The frontend never reads `recent_audit`, so no screen changed. Billing screens are in the Admin's page list only; I did not browse them in a real browser this time.
- Docs probes under `docs/prd-probes/` call the billing GETs without signing in as the Admin; they are old scratch scripts and were left alone. The CI oracle (`docs/postgresql/clinical-db/tools/oracle.py`) already signs in as the Admin.
- The same audit finding noted these were "route definitions confirmed by reading"; the new tests now exercise the responses.
