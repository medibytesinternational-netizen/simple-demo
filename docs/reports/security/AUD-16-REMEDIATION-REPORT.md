# AUD-16 remediation report: outside AI services

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
In live mode the app sends patient text, scanned reports and consultation audio to OpenAI or Hugging Face, and audio to the
MediBytes transcription service. The repo recorded no agreement for that, and the audit trail did not show when any of it
happened. Production would send data as soon as a key was set.

## Your decision
"Gate in production, plus an audit record." Whether an agreement exists is not something the code can know, so the gate is a
setting that a person must turn on.

## What changed
- **Gate.** New setting `OUTSIDE_AI_APPROVED` (default off). With `MEDIBYTES_ENV=production` and the setting off,
  `settings.outside_ai_allowed` is false. Then:
  - `effective_llm_mode` is "cached", so notes, document reading, intake reading, transcript sorting and report templates all use the
    built-in rule readers (this one switch covers every OpenAI / Hugging Face call);
  - the MediBytes transcription client refuses before any network call with 503 "Outside AI services are not approved for this
    deployment... The recording was not sent." (a separate `NotApproved` error, so it is not confused with a 503 from MediBytes).
  Development, test and an unset environment behave exactly as before.
- **Start-up notice.** The server still starts, and logs which keys are being ignored (names only, never a value):
  `Outside AI services are OFF: OPENAI_API_KEY, MEDIBYTES_API_KEY is set but MEDIBYTES_ENV=production needs OUTSIDE_AI_APPROVED=1 ...`.
- **Audit record.** New `services/outside_ai.py::record_call` adds an `outside_ai_call` entry for each call that is made:
  service, purpose, patient (none at intake), outcome (`sent`, `fell_back_...`, `failed_<status>`), and the size (characters or
  bytes), never the text, file or audio. Recorded for: note drafts (`llm.generate_draft`), report templates, transcript sorting
  (`transcript_to_note`), document reading (`run_ocr`), intake document reading (`intake.extract`) and audio upload to MediBytes.
  A refused upload records nothing, because nothing was sent. The entries are saved with the caller's own commit.
- `README.md`: new "Outside AI services" section; the Railway recipe has a commented `# OUTSIDE_AI_APPROVED=1` line.

## Action for you (Railway)
The Railway demo runs with `MEDIBYTES_ENV=production` and both `OPENAI_API_KEY` and `MEDIBYTES_API_KEY` set. After the next
deploy, AI notes and audio transcription will be **off** there until `OUTSIDE_AI_APPROVED=1` is added. I did not add it. It is a
statement that an agreement exists, and for a synthetic-data demo that is your call.

## Tests
- New `backend/tests/test_aud16_outside_ai.py` (15 tests): the gate per environment, no gate when no key is set, the start-up notice
  (no key values in it), unapproved production sends no audio (fake MediBytes saw no call, 503, no audit entry) and reads documents
  with its own reader, and one audit-entry test each for note drafts, document reading, intake reading, audio upload and
  transcript sorting; each checks the entry holds no text from the request; cached mode writes none. Against the old code (before the settings existed) 11 failed and 2 errored; only the "cached mode leaves no entries" test passed. The transcript-sorting test was added after that run.
- Full SQLite suite: 1705 passed, 60 skipped, 1 failed. The one failure was the last test I added (it ran outside a request
  and had no signed-in user, a mistake in my test). It is fixed, and it passes with its file and `test_note_structure.py`
  (23 passed). I did not re-run the whole suite after that one-test fix. An earlier full run had also caught a regression I had
  introduced (a test that swaps in a minimal settings object); that is fixed.
- PostgreSQL not run (no SQL changed).

## Not done / limits
- The audit record says that a call was made, not what the agreement is. The code cannot check that an agreement exists.
- Polling a MediBytes job (status checks) sends only a job id and is not recorded.
- Prompts and context are unchanged: what is sent is the same as before (names, ids and clinical text are not stripped or reduced).
- Region and data-processing terms of OpenAI, Hugging Face and the MediBytes service are not recorded anywhere; that is for the hospital to keep.
- The MediBytes base URL still defaults to the Railway host; I did not change it.
- `LLM_MODE=cached` remains the way to turn the language models off in any environment.
- The existing LLM call log (`LLMCall` rows) already stores the full prompt and context; I did not change it.
