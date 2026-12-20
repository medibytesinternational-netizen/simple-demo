# AUD-21 Remediation Report: raw error text shown to the user

## What was wrong
The app turned every `ValueError` into a 400 and sent `str(exc)` to the browser (global handler and the sign-in middleware in `main.py`). A `ValueError` can come from a library or a parsing mistake, so internal text could reach the user. Three routes (`referrals` x3, `investigations`, `hospital`) re-raised the same text. A draft that failed its format check showed the validator's message (field names and values) as a 502.

## What changed
- New `app/errors.py`: `UserFacingError(ValueError)`. Only this class is shown as written.
- 51 `raise ValueError(...)` sites in user-facing modules now raise `UserFacingError` (same messages, same status codes). Files: audit_chain, routes common/documents/medications/meta, approval f01/f02/f04/f10/f11, auth, cached f10/f11, credits, drafts, identity, insights, medicines, tasks, timeline.
- `main.py`: one helper `_error_text`. A `UserFacingError` keeps its message; any other `ValueError` gets the fixed text "The request could not be processed. Check what was entered and try again." and a log line with the class name only. Used by the global handler and the sign-in middleware.
- `routes/referrals.py`, `investigations.py`, `hospital.py`: `except ValueError` became `except UserFacingError`, so foreign errors fall to the safe handler.
- `services/llm.py`: the schema-failure message is now fixed ("The draft did not match the required format, so it was not saved. Try again."). The detail still goes to `LLMCall.validation_errors`.
- Left alone on purpose: internal modules (audit_verify, db*, file_store, ocr, llm, note_structure, report_templates, ...) and the two pydantic validators, whose messages are field messages.

## Tests
`tests/test_aud21_error_text.py` (6): an unexpected ValueError gets the fixed text; a failed draft format check hides the validator text; a route that re-raises does not pass on a foreign error; plus a guard that scans the user-facing modules for a plain `raise ValueError`. On the old code 4 of 6 failed for the real reason; now 6 pass.
Full SQLite suite after AUD-21: 1733 passed, 60 skipped. (Final run for AUD-21 to AUD-24 is in the AUD-24 report.)

## Remaining risks
- The guard test uses an allow-list of internal files; a new module with a plain `ValueError` meant for the user needs `UserFacingError` (the test says so).
- Messages inside `UserFacingError` are still shown as written; they are the existing deliberate messages, unchanged. I did not re-read every one for personal data.
- Other deliberate handlers (409, 402, 500 storage) were not changed.
