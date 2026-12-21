# PR 12 review fixes: implementation plan

As of 2026-12-10. Applies to branch `security-fixes` at commit `c5c4982`.

## Purpose and scope

You will fix nine problems a code review found in PR #12 (branch `security-fixes`), mostly in commit `c5c4982`, "complete Ponytail audit remediation". Each task below names the file, the bug, the change and the test that proves it.

- **Tasks 1 to 6 are plain bugs.** Fix them as written.
- **Tasks 7 to 9 change behaviour the commit chose on purpose.** Do not start them until Neha Sugumaran or the reviewer confirms the direction in a PR comment. Each of those tasks lists the question to ask. Task 3 (part B) and task 6 also carry one question each.
- **Out of scope:** the dependency upgrades in `6ffed38`, older PR commits, and any refactoring beyond what a task needs.

Every bug fix starts with a failing test. If you cannot make the test fail before your change, stop and ask: either the bug is not what this plan says, or the test does not reach it.

## Before you start

Work on a branch off `security-fixes` and open one PR into `security-fixes`, not into `main`.

```
git fetch origin
git switch -c fix/pr12-review origin/security-fixes
```

Set up once (Windows, PowerShell), following the README:

```
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
cd ..\frontend
npm install
```

Run tests:

| What | Command (from the folder named) |
| --- | --- |
| One backend test file | `backend`: `.\.venv\Scripts\python -m pytest -q tests/test_x.py` |
| One backend test | `backend`: `.\.venv\Scripts\python -m pytest -q "tests/test_x.py::test_name"` |
| Whole backend suite (about 3 min) | `backend`: `.\.venv\Scripts\python -m pytest -q` |
| Frontend tests | `frontend`: `npm test` |
| Frontend type check and build | `frontend`: `npx tsc --noEmit -p tsconfig.json`, then `npm run build` |

Working rules:

1. One commit per task, message `fix: <what>` naming the task number, for example `fix: refuse field edits on a committed document (task 1)`.
2. Write the test first, run it, and see it fail for the reason the task describes. Then fix, and see it pass.
3. Put each test in the existing test file for that area. Copy the fixtures and helpers already used there instead of writing new ones.
4. Do not change behaviour the task does not mention. If a fix seems to need that, ask first.

## Order of work

On day one, post all five questions from tasks 3, 6, 7, 8 and 9 in one PR comment, so the answers arrive while you work on tasks 1 to 5.

| Task | Problem | Area | Before you start | Rough effort |
| --- | --- | --- | --- | --- |
| 1 | Field edits can reopen a committed document | Backend, documents | Nothing | 3 h |
| 2 | Misleading record-number index warning | Backend, startup | Nothing | 1 h |
| 3 | Claim pack: fake event id; totals disagree | Backend and frontend, billing | Part A nothing; part B needs an answer | 2 h + part B |
| 4 | Outbox messages that never fail | Backend, integration | Nothing; mention the 7-day limit in the PR | 2 h |
| 5 | Blank page when a page file is gone | Frontend | Nothing | 2 h |
| 6 | Old rows in UTC after the clock change | Backend, data | An answer decides if a script is needed | 1 h, or 1 to 2 days with the script |
| 7 | Late old FHIR copy replaces a correction | Backend, integration | Neha's answer | 4 h |
| 8 | Allergy alert fires on quoted wording | Backend, safety rules | Neha's answer | 3 h |
| 9 | No overall cap on guessing trusted accounts | Backend, sign-in security | Neha's answer | 3 h |

Effort is a rough guess for someone new to the codebase, including tests. If a task takes twice as long, stop and ask for help.

Tasks 8 and 9 touch patient safety and sign-in security. Ask a senior developer to review them, even if every test passes.

## Task 1: Stop field edits from reopening a committed document

**File:** `backend/app/routes/documents.py`, routes `document_confirm_field` (line 215) and `document_add_field` (line 245).

**The bug.** Both routes check `document.ocr_status == "confirmed"` on the copy they loaded, then write `extracted` and `ocr_status` back later. If another tab commits the document in between, the late write replaces `confirmed` with `reviewed`. A second commit then passes the check and writes a second set of lab results. That is exactly what fix P-01 was meant to prevent.

**The fix.** Make the database check the status at write time, as `_commit_document` already does (lines 302 to 311).

1. Add one helper in `documents.py`, used by both routes:
    ```python
    def _save_fields(db, document, extracted, ocr_status):
        """Write the fields only while the document is still open (not committed)."""
        saved = db.execute(
            update(Document)
            .where(Document.id == document.id, Document.ocr_status != "confirmed")
            .values(extracted=extracted, ocr_status=ocr_status)
            .execution_options(synchronize_session=False)
        )
        if saved.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "This document is already on the timeline")
        db.refresh(document)
    ```
2. In both routes, build the new `extracted` dict and the new status in local variables instead of assigning them to `document`. Remove the `flag_modified` calls. In `document_confirm_field` the status only changes when every field is confident; otherwise pass the current `document.ocr_status`.
3. Call `_save_fields` before `add_audit`, so a refused write leaves no audit entry. Keep the early 409 checks: they still give a fast answer in the normal case.

**Test** (in `backend/tests/test_audit_followup.py`, next to `test_a_commit_working_from_a_stale_copy_writes_nothing` at line 352, which shows the pattern):

1. Create a reviewed document with `_reviewed_document()`.
2. Open a second session `slow`, load the document there, and check its status is `reviewed`.
3. Commit through `client.post(f"/api/documents/{doc_id}/commit")` and record `_lab_events(doc_id)`.
4. Call the route function directly with the stale session: `document_confirm_field(doc_id, ConfirmFieldRequest(index=0, value="999"), slow)`. Expect `HTTPException` with status 409.
5. In a fresh session, check the status is still `confirmed`, field 0 still holds `5.9`, a second commit returns 409, and the lab events are unchanged.
6. Repeat steps 1 to 5 for `document_add_field` with a `ManualFieldRequest`.

Without the fix, step 4 succeeds and step 5 finds status `reviewed`.

## Task 2: Make the record-number index warning say what really failed

**File:** `backend/app/db.py`, function `_ensure_unique_mrn` (line 107).

**The bug.** The function catches `IntegrityError`, `OperationalError` and `ProgrammingError` together and always logs "Medical record numbers are not unique". A locked database (`OperationalError`) gets the same message, so the log blames duplicates while the real cause is hidden. The unique index is then missing without anyone knowing why.

**The fix.**

1. Catch `IntegrityError` on its own and keep the current "not unique" warning for it.
2. Catch `OperationalError` and `ProgrammingError` separately and log a different warning that includes the error text, for example: `"Could not add the unique index on medical record numbers: %s"` with `exc`.
3. Do not re-raise. Startup must still succeed, as it does today.

**Tests** (new file `backend/tests/test_unique_mrn_index.py`, using pytest's `caplog`):

1. Duplicates: drop the index with `DROP INDEX IF EXISTS uq_patients_mrn`, give two patients the same `mrn`, call `_ensure_unique_mrn()`, and expect the "not unique" warning. Restore the data and the index afterwards in a `finally`. This test passes before and after the fix. Its job is to confirm that SQLite reports duplicates as `IntegrityError`. If it does not, stop and ask.
2. Locked database: monkeypatch `app.db.engine.begin` to raise `OperationalError("CREATE UNIQUE INDEX", {}, Exception("database is locked"))`. Expect the new warning containing "database is locked", and no "not unique" warning. This test fails before the fix.

## Task 3: Claim pack: no made-up event ids, and one rule for totals

**Files:** `backend/app/services/claims.py` (line 164 onward and line 315), `frontend/src/types.ts` (line 282), `frontend/src/features/f12/ClaimReviewView.tsx` (lines 314 and 329).

This task has two parts. Do part A. Ask before part B.

### Part A: unbilled rows carry a fake event id (do it)

**The bug.** For each unbilled finding, `claims.py` line 168 sets `"event_id": (item["evidence_event_ids"] or [item["id"]])[0]`. A bed-day finding with no admission or discharge note has no evidence, so `event_id` becomes the finding's own id, such as `leak_ROOM2`, which is not an event. The frontend also uses `event_id` as the table's row key, so two unbilled rows backed by the same note get the same key.

**The fix.**

1. In `claims.py` line 168, stop inventing an event: `"event_id": item["evidence_event_ids"][0] if item["evidence_event_ids"] else None`.
2. In `frontend/src/types.ts` line 282, change `event_id: string` to `event_id: string | null`.
3. In `ClaimReviewView.tsx` line 314, change `rowKey={(item) => item.event_id}` to `rowKey={(item) => item.code}`. The code is unique among unbilled rows, because the leakage check groups services by code. Do not key on the finding id: it is `leak_<event id>`, so two codes documented in one note would share it.
4. In `ClaimReviewView.tsx` line 329, show the evidence chip only when there is evidence, as lines 259 and 295 already do: `item.evidence_event_ids.length ? <EvidenceChip ... /> : null`.
5. Run `npm run build` to catch any other use of `event_id` on these rows.

**Test** (in `backend/tests/test_audit_remaining_billing.py`): set encounter `enc_ipd_1` to a two-day stay (as `test_claim_pack_follows_the_tariff_not_the_typed_line_price` does), delete bill line `bill_room`, and set the admission and discharge notes aside (status `superseded`, as line 76 does). Call `claim_prep` and find the `ROOM2` unbilled row. Expect `event_id` to be `None` and `evidence_event_ids` to be `[]`. Before the fix, `event_id` is `leak_ROOM2`.

### Part B: expected total and underbilled amount disagree (ask first)

`underbilled_amount` now comes from tariff prices (leakage check), but `expected_total_amount` (line 315) still adds up the expected amount typed on each bill line. Example from the existing test at line 45: the room is billed 6000, typed expected 9000, tariff 7000. The pack shows underbilled 1000, but expected minus billed is 3000.

Changing this changes the figure in Neha's test at line 70, so it is a decision, not a bug fix. **Ask in the PR:** "Should `expected_total_amount` follow the tariff, like `underbilled_amount`? If so, should it include unbilled services?" Implement only the answer you get, and update the line 70 test to match.

## Task 4: Mark outbox messages failed after about 7 days of errors

**File:** `backend/app/integrations/outbox.py`, function `deliver` (the retry branch at line 298 onward).

**The bug.** Commit `c5c4982` removed `MAX_ATTEMPTS = 10` so an overnight outage no longer fails orders (fix F-11). That part is right. But now a message that always gets a 5xx or a network error is retried every hour forever. It never shows in the failed count, the retry button never offers it, and its referral never shows as sent. Nobody finds out.

**The fix.** Keep F-11 (short outages never fail), but give up after a long run of errors.

1. Add a constant next to `MAX_DELAY_SECONDS` (line 33): `GIVE_UP_AFTER_ATTEMPTS = 180  # about 7 days of hourly retries; see F-11`. Count attempts, not age: `retry()` resets `attempts` to 0, so a person who retries by hand gets a fresh 7 days.
2. In the error branch, treat `message.attempts >= GIVE_UP_AFTER_ATTEMPTS` like a permanent error: status `failed`, `next_attempt_at = None`, count it in `result["failed"]`, and write the `fhir_message_failed` audit entry. Add `"gave_up": True` to the audit's `after` when the limit, not a 4xx, ended it.
3. Update the F-11 comment so it states the new limit.

**Tests** (in `backend/tests/test_audit_followup.py`, after `test_an_overnight_outage_keeps_the_message_queued` at line 436, reusing `_queued_message` and the `down` transport):

1. Set the message's `attempts` to `GIVE_UP_AFTER_ATTEMPTS - 1`, call `deliver` once with the failing transport, and expect status `failed`, `result["failed"] == 1` and one `fhir_message_failed` audit entry. Fails before the fix: the message stays `queued`.
2. Call `outbox.retry(db)` and expect status `queued` and `attempts == 0`. This proves a hand retry gets a fresh start.
3. The existing overnight-outage test (30 attempts) must still pass unchanged.

**Tell Neha in the PR** that you chose 7 days, so she can change the number if the hospital needs a different window.

## Task 5: Show a reload message when a page fails to load

**Files:** new `frontend/src/components/PageErrorBoundary.tsx`, and `frontend/src/App.tsx` (line 25).

**The bug.** Every page in `App.tsx` now loads on first visit with `lazy()`. After a redeploy the page files get new names, so an open tab asks for a file that no longer exists. `lazy()` then throws while rendering. Nothing in the app catches render errors (there is no error boundary anywhere in `frontend/src`), so React removes the whole app and the clinician sees a blank page.

**The fix.** The app uses `<BrowserRouter>` with `<Routes>` (see `main.tsx`), so react-router's `errorElement` does not apply here. Use a plain React error boundary.

1. Create `PageErrorBoundary.tsx`: a class component with `state = { failed: false }`, `static getDerivedStateFromError() { return { failed: true }; }`, and `componentDidCatch(error)` that logs with `console.error`.
2. When `failed`, render a short message inside the same `page` wrapper the spinner uses, for example "This page could not load. The app may have been updated.", and a button that calls `window.location.reload()`. Use the existing button classes from other pages; do not add new CSS unless you must.
3. In `App.tsx` line 25, wrap the `<Suspense>` in the boundary. Give it `key={location.pathname}` (from `useLocation()`), so moving to another page clears the error. `App` already sits inside `<BrowserRouter>` (see `main.tsx`), so you can call `useLocation()` in `App` directly.
4. Do not reload automatically. If a file is really missing, an automatic reload loops forever.

**Test.** The frontend has no component test setup (no jsdom or Testing Library), and this task should not add one. Check it by hand instead:

1. `npm run build`, then serve the app with the backend as the README describes.
2. Open the app and go to the home page only.
3. Delete or rename one file under `frontend/dist/assets` whose name starts with `Tasks`.
4. Click Tasks. Expect the reload message, not a blank page. Click another page in the menu and expect it to load.
5. Write these steps and the result in the PR description.

## Task 6: Handle times stored before the clock change

**File:** `backend/app/clock.py`, function `now` (line 19). Possibly a new script in `backend/app/scripts/`.

**The bug.** Before `c5c4982`, the real clock returned `datetime.now()`, the server's own local time. In a container that is UTC. It now returns India time (`HOSPITAL_TIMEZONE`), 5.5 hours ahead. Records are stored without a time zone, so an existing database ends up with old rows in UTC and new rows in India time. Nothing converts the old rows.

The real clock is the default: `config.py` line 78 reads `MEDIBYTES_CLOCK` and falls back to `"real"`. So any install not set to demo mode is affected. Example: a task due at 14:00, stored as UTC, now counts as overdue 5.5 hours early and the background job escalates it. Old and new timeline events also sort 5.5 hours apart.

The new clock is correct. Only the existing data is the problem.

**Steps.**

1. **Ask first, in the PR:** "Is there any install running with the real clock on a server set to UTC, whose data must be kept?" Demo installs reset their data and are not affected. A server already set to India time is not affected either.
2. **Whatever the answer,** add an upgrade note to the README next to the run instructions: since this release, times are India time; databases written by a UTC server before it need their stored times shifted by +5:30.
3. **Only if the answer is yes,** write a one-time script `backend/app/scripts/shift_times.py`:
    - It takes `--hours 5.5` and `--before <upgrade time>` and shifts every naive `DateTime` column, in every table in `Base.metadata`, for rows stamped before that time.
    - It runs with `--dry-run` by default and prints the row count per table. It writes only with `--apply`, inside one transaction.
    - It refuses to run twice, by recording that it ran (for example, an audit entry) and checking for it first.
    - Test it on a copy of a seeded SQLite database: one task due at 14:00 before the shift is due at 19:30 after it, and a second `--apply` is refused.
    - Ask a senior developer to review this script before anyone runs it on real data. It changes every stored time.

## Task 7: Do not let a late old copy replace a FHIR correction (ask first)

**Files:** `backend/app/integrations/ingest.py` (lines 107 to 118) and `backend/app/integrations/fhir.py` (lines 430 to 443).

**The bug.** Fix F-03 made opaque (non-numeric) FHIR version ids work: any version not seen before now counts as a correction and replaces the current copy. That is deliberate, and Neha's tests in `test_audit_followup.py` (lines 166 to 189) check it. But with opaque ids nothing tells "newer" from "older". If the corrected copy `v-b7` arrives first and a delayed resend of the original `v-a1` arrives after it, `v-a1` replaces the correction and the chart shows the wrong potassium value again.

**Ask in the PR before starting:** "For opaque version ids, may we use `meta.lastUpdated` to skip a copy that is older than the one we hold? When neither copy has `lastUpdated`, should we keep accepting it as a correction, as now?"

**The fix, if Neha agrees.**

1. In `fhir.py`, read `lastUpdated` next to `versionId` (line 430) and store it in the payload as `external_updated`, next to `external_version` (line 443).
2. In `ingest.py`, after the existing checks and before `supersedes = ...` (line 118): when the incoming version is not a number, and both the incoming item and the current copy have `external_updated`, skip the item if its time is not later than the current copy's. Use the same skip reason as the existing branch.
3. Compare times as parsed datetimes, not strings. FHIR times can carry different zone offsets. `parse_time` in `fhir.py` (line 40) already parses them.
4. Leave the numeric-version path and the "no version at first" path unchanged.

**Tests** (in `test_audit_followup.py`, next to the F-03 tests):

1. Add an optional `last_updated` argument to the `lab()` helper in `test_s17_integration.py` (line 115) that puts `lastUpdated` into `meta`.
2. Ingest `v-b7` with `lastUpdated` 10:05 (value 6.8), then `v-a1` with 10:00 (value 2.1). Expect `skipped == 1` and the current value still 6.8. Fails before the fix.
3. The reverse order (`v-a1` at 10:00, then `v-b7` at 10:05) must still supersede.
4. All existing F-03 cases (lines 166 to 189) must still pass unchanged.

## Task 8: Stop the allergy alert (R5) firing on quoted wording (ask first)

**Files:** `backend/app/services/claims.py`, function `no_known_allergies_quote` (line 49), and `backend/app/services/approval/f05_assertion.py`, function `says_no_known_allergies` (line 30). Rule R5 in `backend/app/services/rules.py` (line 258) calls the first.

**The bug.** R5 and the claim pack now share one test for "this note says no known allergies". That sharing is deliberate: Neha's test `test_nursing_summary_saying_no_known_allergies_raises_both_the_billing_conflict_and_r5` (`test_audit_remaining_billing.py`, line 73) checks both fire together. But the shared test matches the words `no known (drug) allergies` anywhere in a sentence, with no check of what surrounds them.

Example: the patient's allergy list has penicillin, and an admission note says "Penicillin rash. Previously recorded as no known allergies at OPD." The note correctly reports an old mistake. R5 still raises a critical "Contradicting allergy documentation" alert against it, and the claim pack lists it as a conflict.

**Ask in the PR before starting:** "Should the shared check ignore a match that is negated or reported as past (`not`, `never`, `previously recorded as`, `was documented as`)? Or should R5 go back to the structured checks it used before `c5c4982`?" Recommend the first option, because it keeps R5 and the claim pack in agreement.

**The fix, if Neha picks the first option.**

1. The same wording problem exists in two places, and both must be fixed:
    - `no_known_allergies_quote` in `claims.py` (line 53) searches the note's sentences with `NO_ALLERGY_RE`.
    - `says_no_known_allergies` in `f05_assertion.py` (line 30) uses `NO_ALLERGY_PATTERN`. When a drafted note is approved, `mark_no_known_allergies` (line 38) uses it to set `assertion = "no_known_allergies"` on the stored event. `claims.py` line 64 then treats that assertion as "no known allergies", so fixing only the sentence search leaves R5 firing for every approved F1 to F4 note.
2. In `f05_assertion.py`, add one function that decides for a piece of text, for example `asserts_no_known_allergies(text) -> bool`. For each match of `NO_ALLERGY_PATTERN`, look at the text before it in the same sentence. Skip the match when that text ends with a negation (reuse `NEGATION_BEFORE_RE` from `claims.py`, line 25) or with a reporting phrase, for example `REPORTED_BEFORE_RE = re.compile(r"\b(?:previously|earlier|formerly|wrongly|incorrectly)?\s*(?:recorded|documented|noted|listed|charted)\s+as\s*$", re.IGNORECASE)`.
3. Use that function in `says_no_known_allergies`, and in `no_known_allergies_quote` in place of the `NO_ALLERGY_RE.search(s)` test. If importing between the two modules creates an import cycle, keep the import inside the function, as `claims.py` line 59 already does.
4. Leave the rest of `no_known_allergies_quote` (the OPD format and payload checks) unchanged.

**Tests:**

1. In `test_audit_remaining_billing.py`, next to the line 73 test and built the same way with `inject_event`: body "Penicillin rash. Previously recorded as no known allergies at OPD." gives no R5 finding for this note and no allergy contradiction in the claim pack. Fails before the fix.
2. Unit test for the approval path: `says_no_known_allergies({"assessment": ["Penicillin rash. Previously recorded as no known allergies at OPD."]})` is `False`, and `says_no_known_allergies({"assessment": ["No known allergies."]})` is `True`. The first fails before the fix.
3. The existing line 73 test ("Stable overnight. No known allergies.") must still raise both, and every existing allergy test (search `tests/` for `no_known_allergies`) must still pass.

## Task 9: Cap password guessing against trusted staff accounts (ask first)

**File:** `backend/app/services/auth.py`, class `LoginThrottle` (line 131).

**The bug.** Change G3 lets a username that signed in from an address in the last 7 days skip that address's cap of 50 failures (`retry_after`, lines 179 and 180). The goal is good: one person failing many sign-ins behind a shared hospital address should not lock out staff who already work there. But now the only limit left for those usernames is 5 failures each per 15 minutes. With 100 clinicians signed in this week, someone on the hospital network can try 5 passwords on each of them, 500 guesses every 15 minutes, where the old cap stopped them at 50.

**Ask in the PR before starting:** "May we add a separate cap of 50 failures per 15 minutes against trusted usernames at one address? Failures against unknown names would not count toward it, so the case G3 fixed still holds. The trade-off: someone who knows staff usernames could make 50 failed attempts against them and pause sign-in for every trusted account at the shared address for up to 15 minutes. Today that same person gets 500 or more password guesses instead. Which risk do you prefer?" Implement only if Neha accepts the cap.

**The fix, if Neha agrees.**

1. Add `PER_ADDRESS_TRUSTED = 50` next to `PER_ADDRESS` (line 147).
2. In `failed()`, when the username is trusted at that address (`_is_trusted`), also record the failure under the key `("trusted_address", address)`.
3. In `retry_after()`, for a trusted username, check the per-username-and-address limit and the new `("trusted_address", address)` limit, instead of only the first.
4. Update the class docstring's G3 paragraph to describe the new cap.

**Tests** (in `test_audit_followup.py`, next to the G3 tests at line 101, using the `_throttle` helper):

1. Mark 20 usernames as trusted at one address with `succeeded`. Fail each of them 3 times (60 failures, under the per-user limit of 5). Expect `retry_after` for a 21st trusted username to be above 0. Fails before the fix: it returns 0.
2. The four existing G3 tests (lines 111 to 155) must still pass unchanged. In particular, 50 failures against unknown names must still leave trusted staff free to sign in.

## Finishing

Before you open the PR:

- [ ] Each finished task is its own commit, and each new test failed before its fix (say so in the PR).
- [ ] Whole backend suite passes: `.\.venv\Scripts\python -m pytest -q` from `backend`.
- [ ] `npx tsc --noEmit -p tsconfig.json`, `npm test` and `npm run build` pass in `frontend`.
- [ ] Task 5's manual check is done and written up.
- [ ] No task changed behaviour it does not mention.
- [ ] After pushing, CI is green on the PR: the backend tests, and the frontend type check, tests, build and `npm audit`.

Open the PR from `fix/pr12-review` into `security-fixes`. In the description, list each task with its commit, the test that proves it, and any answer from Neha it relied on. List the tasks you did not do, and why (for example, "task 7: waiting for Neha's answer"). Request review from Neha and the original reviewer.

If a test you did not write starts failing, do not change that test to make it pass. Find out which of your changes broke it, and ask if the old behaviour looks wrong.
