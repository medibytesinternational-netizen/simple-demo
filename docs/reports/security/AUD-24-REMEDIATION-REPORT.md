# AUD-24 Remediation Report: smaller frontend and data-quality items

| Item | Result |
| --- | --- |
| Sign-out kept the stored open patient (`mb_patient`) | **Fixed** in `frontend/src/api.ts`: sign-out and a 401 (session ended) clear it, so the next person on that browser does not inherit it. |
| Google Fonts load from Google | **Your decision: leave it, document it.** Noted in the README open items (fix = self-host `@fontsource/inter` and tighten the CSP). |
| `VITE_DEMO_MODE=true` on every Netlify build | **Your decision: keep.** It is the frontend-only preview by design; the file's comment already says to remove it once a backend is connected. No change. |
| Fields that take any text length | Covered by AUD-14 (note, patient, reading and manual-field limits). Not widened further. |
| `GET /patients` and `/hospital/patients` list every patient to any signed-in role | **Not changed**: the accepted Phase 3 limit; changing it needs your approval. |

## Tests
`tests/test_aud24_frontend_items.py` (2, source-level): both fail with the lines removed, pass with them. `tsc --noEmit` clean. I did not run this in a real browser, so the behaviour is checked in the source, not on a screen.

## Full-suite result
Full SQLite run on the final code: 1740 passed, 2 failed, 60 skipped. The 2 failures were the older escalation-on-read tests named in the AUD-22 report; after updating them, those files plus `test_f15_tasks.py` and the AUD-22 tests pass (100). I did not re-run the whole suite a second time after that test-only change.

## Remaining risks
- A 401 caused by something other than an ended session would also drop the open patient; the user would pick it again.
- Fonts still go through Google until you choose to self-host.
