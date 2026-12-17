# AUD-02 remediation: nurse progress-note role bypass

Date: 16 Dec 2026 · Branch `feat/admin-tabs` · Baseline `caf1144` (AUD-01 changes are also uncommitted in the tree) · Audit: `MEDIBYTES-SECURITY-AUDIT-2026-12-16.md`
Scope: AUD-02 only. Nothing committed, pushed or staged. No permission table entry, clinical rule or role was changed.

## 1. Summary
A nurse could sign a progress note into the doctors' table by sending `role: "doctor"` (or no role, or a different `format`) with the approval. The permission check looked at the saved draft, but the approval then replaced the saved content with the request's content and chose the table from that. The table and format a progress note was made with are now fixed: an edit or an approval cannot change them, and the permission check and the write now read the table the same way.

Status: **fixed in the working tree and tested. Not committed.**

## 2. Root cause
All in `backend/app/services/drafts.py` (line numbers before the fix):

1. `may_act_on_draft` (617-631) reads the **saved** `draft.content["role"]`. For a nurse-table draft a nurse is allowed to approve (`table == "nurse" and may_write("nurse")`). For a draft with no role it used `progress.default_role()`, which is "nurse" for a nurse.
2. `approve_draft` (427-431) then did `draft.content = body.content` (only type-checked: `role` is any of `doctor`, `nurse`, `None`; `format` is any string).
3. The timeline event table is chosen from the **new** payload (449-450): `role if role in EVENT_TYPE else "doctor"`. So `role: "doctor"`, `null` or missing all land in the doctors' table. A changed `format` takes the older, non-progress-note path (event type `progress_note`).
4. `update_draft` (PATCH) had the same replacement, so the table could be changed by editing first, then approving. A Junior setting `role` to `null` on a doctors' draft also let a nurse approve it through the `default_role()` fallback.

Effect: a nurse-signed note in the doctors' table with no Senior approval, and `raise_requests_for_note` raises investigation requests from it (the CT and CBC in the test text), which is a doctor-only side effect.

## 3. Reproduction (runtime, before the fix)
The new test file run against the unfixed code: **5 failed, 4 passed.** Failing:
- a nurse approves her own draft with `content.role = "doctor"`: the note lands in the doctors' table and raises the requests;
- the same with `role = null`;
- the same with `format = "progress_v1"` and an examination and plan;
- editing (PATCH) a note's role or format changes it;
- a Junior sets a doctors' note's role to `null`, then a nurse approves it: 200 instead of 403.
The 4 that pass are the legitimate flows (a nurse signs her own note, a Senior signs the doctors' table, a Junior edits without changing the table, a nurse is refused a doctors' draft).

## 4. The change
File: `backend/app/services/drafts.py` (+23 / -2). No other source file.

- `_progress_table(content)` returns `"doctor"` or `"nurse"`; a missing or unknown role is `"doctor"`, matching how approval picks the event.
- `_keep_progress_table(draft, content)`: for an F4 draft that was saved as `progress_v2`, sets the incoming content's `format` to `progress_v2` and `role` to the saved table. Other drafts are untouched.
- `update_draft` and `approve_draft` call it when they replace the content.
- `may_act_on_draft` now uses `_progress_table(content)` instead of `content.get("role") or progress.default_role()`.

The permission rules themselves (who may edit, approve, reject) are unchanged. The check and the write now agree on the table.

## 5. Behaviour changes to know about
- **Pinned, not rejected.** A request that sends a different `role` or `format` is not refused; the saved values are kept (the audit entry shows the kept content). I did not trace the web app's edit flow; because the saved values are kept, it keeps working whatever role or format it sends.
- **A saved progress draft with no role** is now treated as a doctors' table draft (needs a Senior), not as the acting user's table. The app always sets a role when it creates a progress draft (`create_draft`), so this applies only to a malformed draft.
- `draft_to_dict.allowed_steps` and the Admin counts in `insights.py:916` use `may_act_on_draft` and follow the same reading.

## 6. Tests
New file `backend/tests/test_aud02_progress_table.py` (9 tests, SQLite, cached mode, the existing `user(...)` header helper):
1. A nurse cannot sign her note into the doctors' table (`role = doctor`).
2. The same with no role.
3. The same with a changed `format`.
4. Editing cannot change the table or format (three variants).
5. A doctors' note edited to have no role still needs a Senior (nurse gets 403, no requests raised).
6. A doctors' draft is refused to a nurse (and `allowed_steps` omits "approve" for her).
7. A nurse still signs her own note, with and without sending the content, including an edited note text.
8. A Senior still signs the doctors' table and the note still raises its CT and CBC requests.
9. A Junior still edits a doctors' note and keeps its table.

## 7. Results (as run, SQLite)
| Run | Result |
|---|---|
| New tests before the fix | 5 failed, 4 passed |
| New tests after the fix | **9 passed** |
| New tests plus the draft, progress, permission and security suites (`test_f04_progress`, `test_progress_notes`, `test_progress_investigation_orders`, `test_patient_progress`, `test_role_permissions`, `test_f01_consult`, `test_f02_admission`, `test_f03_round`, `test_f09_discharge`, `test_f10_investigation`, `test_f11_referral`, `test_f16_timeline`, `test_single_doctor`, `test_phase1_security`, `test_phase3_patient_access`, `test_fix19_r6_note_text`) | **453 passed, 2 skipped**, 0 failed |

Not run: the PostgreSQL suites (the change is plain Python and touches no query), and the full SQLite suite.

## 8. Files changed
- `backend/app/services/drafts.py` (modified)
- `backend/tests/test_aud02_progress_table.py` (new)
- This report, outside the repo.
`git status` now: 2 modified (`main.py` from AUD-01, `drafts.py`), 2 untracked (the two new test files), 0 staged. Still `feat/admin-tabs`.

## 9. Remaining risks
1. **Not deployed or committed.**
2. **Other drafts types** keep the same shape (the content sent with an approval replaces the saved content). Only the permission that depends on a field inside the content is affected: I checked the revenue drafts (`REVENUE_DRAFTS`), F9 discharge and the other features, whose permission depends on the feature, not on a content field. They are not changed.
3. **By design, not changed:** a Senior may approve a nurse-table note (the table's rule "doctors' rows need a Senior" does not forbid it); Junior doctors may edit a nurse's draft.
4. **Other audit findings** that touch the same area are untouched: AUD-09 (duplicate approvals under concurrency) and AUD-17.
5. A clinical-lead sign-off on the rule "nurse signs only the nurse table" is still worth recording; this change only makes the code follow the rule that the table and comments already state.
