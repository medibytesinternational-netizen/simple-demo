# AUD-14 remediation report: upload and request size limits

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
1. `POST /documents/upload` read the whole file (`file.file.read()`) and only then checked the 12 MB limit. The intake and
   audio routes already read at most the limit plus one byte.
2. Nothing in front of the routes limited the size of a request body, so a signed-in user could send a body of any size.
   Reproduced: a 5 MB task title was accepted (200).
3. Many request fields had no length limit: the note transcript and title, a new patient's phone, allergies, problems and
   intake ids, an ICU reading's label, value, unit and device, a manual document field.

## What changed
- `routes/documents.py`: the upload reads at most 12 MB + 1 byte. Same status (400) and message as before.
- New `backend/app/request_limits.py`, added in `main.py` just inside the security-headers layer (so a refusal carries the
  headers) and outside the session and sign-in checks. For every request except GET, HEAD and OPTIONS:
  - file uploads (multipart): 26 MB (the 25 MB audio limit plus form overhead);
  - everything else: 4 MB.
  An oversized body answers 413 "The request is too large" before any route code runs. It is judged from the declared
  length, and a body sent in pieces is counted as it arrives. The routes keep their own tighter checks (12 MB documents,
  25 MB audio with their own 413 messages).
- Field limits (422 when exceeded): `NoteGenerateRequest` transcript 200,000 characters, title 300, event id 100;
  `PatientCreate` phone 30, allergies and problems at most 50 items of 200 characters, intake ids at most 20 of 100;
  `ReadingRequest` category 50, label 200, value 500 (also when sent as a number), unit 50, device 100, time 64, encounter 100;
  `ManualFieldRequest` name 200, value 5000, unit 50, range 200, date 64.

## Tests
- New `backend/tests/test_aud14_size_limits.py` (19 cases): the upload read is always bounded (spy on every read call;
  the old code made an unbounded read) and a file exactly at 12 MB is still accepted; a 5 MB JSON body, a 30 MB upload and a
  chunked body are all refused with 413 and nothing is created; the 25 MB audio route still answers with its own 413; ordinary
  requests still work; ten oversized-field cases and the manual-field cases give 422; ordinary readings still pass.
  Against the old code 13 of 19 failed (one of those, the chunked body, failed on a mistake in my test, so I did not see it fail for the real reason); all 19 pass now.
- Full SQLite suite: **1688 passed, 60 skipped, 0 failed**. PostgreSQL not run (no SQL changed).

## Limits and notes
- The numbers (4 MB, 26 MB, and the field sizes) are my choices, not clinical rules. If any real note, transcript or form is
  larger, say so and I will raise it. I checked no real frontend payload against them beyond the existing tests.
- Only the fields the audit named got limits. The other ~25 request models (task details, reject reasons, consent notes and
  so on) have none of their own; the 4 MB body limit is what bounds them. `content: dict` in drafts has no field limit either, only the body limit.
- A refused upload is answered before the body is fully read, so some browsers show a network error instead of the 413 text.
- The limit is in the app. Uvicorn and the hosting proxy have their own limits that I did not set or check.
- Starlette still spools an upload to a temporary file as it parses it, up to the 26 MB front limit.
