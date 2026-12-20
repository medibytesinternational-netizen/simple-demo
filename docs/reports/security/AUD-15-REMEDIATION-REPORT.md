# AUD-15 remediation report: swallowed errors when opening a generated document

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
After a discharge summary or a referral is generated, the page opens it in a new tab with
`openStoredFile(id).catch(() => undefined)`. If the browser blocked the new tab or the file could not be fetched, nothing was
shown. The document had been saved, but the clinician saw nothing and could think it was not made. Because the open runs after
an awaited request, the browser's pop-up blocker is a likely cause in practice. The "View / Print" button in the discharge list
had no handler at all (an unhandled promise error, also invisible). On the referral page the form is removed once the referral
is approved, so an error set inside the form would have vanished with it.

## What changed (frontend only)
- `features/f09/DischargeReport.tsx`: one `open()` helper shows a red alert box on failure. After "Generate report" it says the
  summary was generated and saved but could not be opened, and to use View / Print below, followed by the reason. The "View / Print"
  button uses the same helper ("The report could not be opened. <reason>").
- `features/f11/ReferralForm.tsx`: the message lives in the parent page, so it stays after the form closes: "The referral was approved
  and saved to the timeline, but it could not be opened: <reason> Open it from the timeline (Print / open)."
- Other call sites (progress notes, timeline, new patient) already showed errors; unchanged.
- `tsc --noEmit`: no errors.

## Tests
- Real browser (headless Chrome, a scratch page that renders the two real components with a stubbed API whose file download
  fails with a 500), old code against new:
  - discharge, "View / Print" fails: old shows nothing; new shows the message.
  - discharge, generate then the file fails: old nothing; new shows the message.
  - referral, approve then the file fails: old nothing; new shows the message after the form has closed.
- New `backend/tests/test_aud15_open_errors.py` (3 tests, reads the page source, as other tests here do): no `openStoredFile`
  call swallows its error, and every call has a handler. On the old files it flags exactly `DischargeReport.tsx:21`, `:57` and
  `ReferralForm.tsx:144`; it passes now.
- Backend tests that read the frontend source (14 files): 440 passed, 3 skipped, 0 failed. The backend is unchanged, so the
  full suite was not re-run for this one.

## Not changed (stated)
- The pop-up blocker itself: `openStoredFile` still opens its tab after the generate request has finished, so a strict blocker
  can still stop it. Now the clinician is told, and the document is reachable from the list or the timeline. Opening the tab inside the
  click and filling it later would be a bigger change to the page flow.
- I used a stubbed API in the browser check, not the real backend, and did not test a real pop-up blocker.
- The frontend has no test runner, so the browser check is a one-off script in my scratch folder, not part of the repo.
