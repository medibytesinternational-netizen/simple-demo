# AUD-12 remediation report: PDF page cap and silent read failures

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
- `services/ocr.py::_pdf_pages` read only the first 10 pages of a PDF, with no warning. A 12-page lab PDF with results on
  pages 11-12 gave no fields for them. A clean first page could even be saved to the timeline on its own.
- A PDF that could not be opened returned no pages and no message (`except Exception: return []`).
- A failed live-AI read was swallowed in `run_ocr` with no log and no audit detail; the same in `services/intake.py::extract`.
- In live mode the model was sent only the first 20000 characters of the text, again with no sign it had been cut.

## Your decisions
Cap of **50 pages**. A longer PDF: **read the first 50, force a human check**.

## What changed
- `services/ocr.py`
  - `MAX_PDF_PAGES = 50`. New `_pdf_read(data)` returns the page texts, the page count of the file and the error class name
    (and logs a warning on failure). `_pdf_pages` and `_pdf_text` still exist and use it, so the intake reader gets the 50-page cap too.
  - `run_ocr`: if the file has more pages than were read, `extracted["warnings"]` says "Only the first 50 of 60 pages were
    read. Check the rest of the file by hand before saving." and the status is `needs_confirmation`, never `reviewed`, so a
    lab report is **not** auto-saved. Once a person confirms the values, the normal confirm and commit steps work as before.
  - A PDF that cannot be opened adds a warning ("could not be read (ErrorName)") and goes to manual entry as before.
  - When the model was used and the text was longer than `LIVE_TEXT_LIMIT` (20000, the old number), it is the same: a
    warning and a person must confirm. The limit itself is unchanged.
  - The audit entry `document_ocr_completed` now records `pages_total`, `pages_read`, `truncated`, and `read_error` or
    `live_error` when they happen. Only the error class name is stored, not its message (it can carry request details).
  - A failed live read now logs a warning (class name only) and then falls back to the text layer, as before.
- `services/intake.py`: the swallowed live-read error now logs a warning (class name only). Behaviour is unchanged.
- Frontend: `Documents.tsx` shows each warning as an amber banner above the extracted fields; `features/f08/types.ts` gets
  the optional `warnings` field. `tsc --noEmit`: no errors.

## Tests
- New `backend/tests/test_aud12_pdf_pages.py` (8 tests, built from real multi-page PDFs): a result on page 12 is read; exactly
  50 pages gives no warning and is still auto-saved; 60 pages reads 50, warns, needs confirmation, no timeline events, audit
  has 60/50/true; a person can confirm and commit that document; a broken PDF is recorded and logged; a scan with no text
  layer has no read error; a failed live read records only `RuntimeError`, not its message; the 20000-character cut warns and
  blocks auto-save. Against the old code 6 failed for the real reason and 1 (the 20000-character test) failed on a mistake in my test setup, so it was not seen failing for the real reason; the scan test passes either way.
- Full SQLite suite: **1656 passed, 60 skipped, 0 failed**. PostgreSQL not run (no SQL changed). The new banner was
  type-checked but not looked at in a browser.

## Not changed / limits
- Pages past 50 are never read. A longer file needs a person to read the rest.
- The intake reader (previous prescription or discharge summary at registration) gets the 50-page cap but does not show a
  truncation warning; only a log line for failures.
- Live mode reads the PDF text twice (once for the model, once to check the cut); it costs a second text extraction of at most 50 pages.
- Scanned PDFs with no text layer still go to manual entry; the model is not sent page images for them.
- The page cap and the 20000-character limit are plain constants in `ocr.py`, not settings.
