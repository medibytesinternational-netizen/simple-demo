# AUD-08 remediation report: confirmed document edit guard

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
`POST /documents/{id}/fields` refuses a document whose `ocr_status` is `confirmed` (409, "This document is already on the
timeline"). `POST /documents/{id}/confirm-field` had no such check. On a document already on the timeline, a doctor could
change a stored value; when every field was then confident, the status was set back from `confirmed` to `reviewed`, so
`/commit` could run again and write altered or duplicate lab events. Clean lab reports are saved automatically on upload
(status `confirmed`), so they were exposed too.

## What changed
One guard in `backend/app/routes/documents.py::document_confirm_field`, placed right after the document is loaded and
before anything is changed: `if document.ocr_status == "confirmed": raise HTTPException(409, "This document is already on the timeline")`.
Same status code and message as `/fields` and `_commit_document`. No other behaviour changed: a document still under
review (`needs_confirmation`, `reviewed`, `needs_manual_entry`) is confirmed exactly as before.

## Tests
- New `backend/tests/test_aud08_confirmed_document_guard.py` (4 tests): after a commit, a changed value is refused with 409, the stored value stays, the status stays `confirmed`, `/commit` is still 409, and no extra timeline events or audit entries appear; an auto-committed clean report is refused too; a document under review can still be confirmed (200, `reviewed`); both routes give the identical 409 and message. 3 failed before the fix (the edit was accepted with 200), all 4 pass now.
- Every test file touching document upload or confirmation (13 files, including `test_f08_documents`, `test_auto_commit_labs`, `test_fix23_ocr_and_preauth`, `test_insights`, `test_role_permissions`, `test_phase1_security`): **436 passed, 9 skipped, 0 failed**.
- Full SQLite suite and PostgreSQL suites not re-run; the change is a single status check with no SQL.

## Notes
- The Documents page only shows "Confirm value" for fields below 0.8 confidence, which a confirmed document cannot have (commit refuses pending fields), so no screen sends this request for a confirmed document. I did not open the page in a browser.
- Not changed (out of scope): the guard is by `ocr_status` only, same as the sibling route; it does not add a database-level rule.
