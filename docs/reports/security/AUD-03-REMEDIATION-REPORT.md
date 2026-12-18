# AUD-03 remediation report: routes that block the server

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## The problem
The server runs one worker. A route written as `async def` runs on the event loop. When it calls a slow
blocking function there (the OpenAI client has a 60 s timeout), every other request waits, including
`/api/health`.

## What was wrong (confirmed by test, not just by reading)
| Route | Slow call on the event loop |
|---|---|
| `POST /api/documents/upload` | `run_ocr` -> `_live_extract` (OpenAI) |
| `POST /api/intake/document` | `intake.extract` -> `_live` (OpenAI) |
| `GET /api/intake/{id}` (audio) | `generate_report_template`, `intake.extract` (OpenAI) |
| `GET /api/notes/transcriptions/{id}` and `GET /api/notes/transcribe/{id}` | `create_report_draft` -> `generate_report_template` (OpenAI) |
| Both note polls and the intake poll | `refresh_transcription_status` -> `apply_api_status` -> `save_transcript` -> `transcript_to_note` (OpenAI). Found while testing; it was not named in the audit. |

## The fix (6 small edits)
- `routes/documents.py`: `document_upload` is now a plain `def` (runs in the thread pool). `await file.read()` became `file.file.read()`. Same bytes, same 12 MB check.
- `routes/platform.py`: `intake_document` is now a plain `def`, same read limit. In `intake_status` the two model calls run through `run_in_threadpool`.
- `routes/notes.py`: both poll routes run `create_report_draft` through `run_in_threadpool`.
- `services/transcription.py`: `refresh_transcription_status` still awaits the MediBytes HTTP call on the loop (that is async and fine), then runs `apply_api_status` through `run_in_threadpool`. It stays inside the same `try`, so error handling is unchanged.

No permission, credit, consent, audit or clinical rule changed. The order of operations is the same.
Identity and request context travel into the worker thread (the same way every existing plain `def` route works).

## Tests
New file `backend/tests/test_aud03_nonblocking_routes.py`, 5 tests. Each swaps the live model call for a fake that records whether it ran on the event loop, then calls the real route.
- Before the fix: 5 of 5 failed ("ran on the event loop").
- After the fix: 5 of 5 pass.

Related suites (SQLite) after the fix:
- 670 passed, 16 skipped: every test file that calls the changed routes, plus AUD-01, AUD-02, `test_phase1_security`, `test_role_permissions`.
- 35 passed: `test_medibytes_transcription`, `test_medibytes_note`.

## Files changed
- `backend/app/routes/documents.py`, `routes/platform.py`, `routes/notes.py`, `services/transcription.py`
- New: `backend/tests/test_aud03_nonblocking_routes.py`

## Remaining risks
- `POST /api/notes/transcribe`, `POST /api/intake/audio` and the first parts of the poll routes still do short database reads and commits on the event loop. They make no model call, so each takes milliseconds. Moving the whole database layer off the loop is a bigger change and was not done.
- A worker thread now holds the request's database session during the model call (the same as every other plain `def` route). The thread pool has 40 threads by default, so many slow model calls at once can still queue each other, but they no longer block health checks or other routes.
- `credits.charge` still holds its row lock until commit during the model call in `document_upload` and `intake_document`. That is a lock-duration question, not an event-loop one, and is not part of AUD-03.
- Not run: the PostgreSQL suites and the full SQLite suite. The change touches no SQL, but PG was not exercised.
- Out of scope, untouched: unbounded `file.read()` in `document_upload` (AUD-14) and the 10-page PDF limit (AUD-12).
