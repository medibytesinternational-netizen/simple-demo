# AUD-06 remediation report: browser security headers

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
The FastAPI-served app and the Netlify preview sent no Content-Security-Policy, no framing protection, no
Referrer-Policy, no Permissions-Policy and no HSTS. The page could be framed (clickjacking). The note-viewer
iframe used `sandbox="allow-modals allow-same-origin allow-scripts"`, a pair that lets any script in the
frame run as the app itself. The new-tab opener had no protection against the new page reaching back.
(The audit found no live exploit; these were defences missing against a future missed escape.)

## What changed
| File | Change |
|---|---|
| `backend/app/security_headers.py` (new) | One place for the header values. CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, `Permissions-Policy` (microphone for this site only; camera, geolocation, payment, usb off), and HSTS in production only. |
| `backend/app/main.py` | An outermost middleware sets them on every response, so 401/403 refusals and static files carry them too. |
| `netlify.toml` | A `[[headers]]` block with the same values, plus HSTS. A test keeps it equal to the backend. |
| `frontend/index.html` + new `frontend/public/theme-init.js` | The inline theme script moved to its own file so the policy can forbid inline scripts. Same code. |
| `frontend/src/features/f16/EventBody.tsx` | Note-viewer iframe is now `sandbox="allow-modals allow-scripts"`: `allow-same-origin` removed, so the frame has no access to the app. Print inside the frame still works. |
| `frontend/src/api.ts` | The new tab opened for print/open now has `tab.opener = null` (a plain `noopener` would also drop our own handle to set its address); the demo claim-pack link uses `noopener`. |

The policy: `default-src 'self'`; scripts only from this site plus one hash for the Print button's exact
`window.print()` handler (`unsafe-hashes`); styles from this site, inline style attributes, and Google Fonts
(Inter is still loaded from there); fonts from Google; images `data:`/`blob:`; connections to this site only;
frames `self`/`blob:`; no plugins; `base-uri`, `form-action` self; `frame-ancestors 'none'`.

No feature was removed. No permission or clinical rule changed.

## Tests
- New `backend/tests/test_aud06_security_headers.py` (12 tests): headers on 200, 401 and signed-in responses; the policy forbids unsafe inline/eval, external script hosts and framing; HSTS only in production; the only inline handler anywhere in the backend's generated pages is `window.print()` and the hash covers it (a new inline handler or `<script>` fails the test instead of silently breaking Print); no inline script in `index.html`; no iframe combines `allow-scripts` with `allow-same-origin`; the new tab drops its opener; Netlify's headers equal the backend's. Failed (module missing) before the change, all 12 pass now.
- AUD-01 to AUD-06 tests, plus `test_phase1_security`, `test_role_permissions`, `test_voice_upload`, `test_patient_registration`, `test_s17_integration`: **384 passed, 6 skipped, 0 failed**.
- Frontend: `tsc -b` clean and `vite build` succeeds (in a scratch copy with the new files).

## Real-browser check (Chrome, headless, scratch server on a spare port, throwaway database and password)
- Signed in as the Senior doctor and the Admin. Visited 18 pages (patient, timeline, progress, notes, safety, tasks, documents, discharge, dashboard, patients, new patient, audit, staff, credits, revenue, activity, performance). **0 policy violations, 0 script errors, 0 failed requests.** The only console errors are the expected 401 before sign-in and a 400 from my own test request.
- The theme script file ran (theme applied).
- A real generated note page (made by the app's own template) in the sandboxed iframe: loaded, Print button ran its handler, no violations, and the frame could not read the app's storage (`SecurityError`).
- The same page in a new tab, opened the way `api.ts` opens it: loaded, `window.opener` is `null`, Print ran, no violations.
- Negative control: an inline `onclick` and an inline `<script>` in a page made by the app were **blocked** (violations reported), so the policy is really being enforced.
- A PDF in a frame rendered the same with and without the policy (compared screenshots).
- I stopped the two scratch servers I started (ports 8765, 8766). I did not touch anything else.

## Not done / risks
- **Not exercised in a browser:** the Netlify preview itself (needs a deploy), audio recording and playback, the live consultation-capture flow, scanned-image display, and the print dialogs (print was stubbed to check the handler ran). `media-src blob:` and `microphone=(self)` are set for them but unverified.
- **Browser support:** the Print button depends on `unsafe-hashes` (Chrome, Edge, Firefox, Safari current versions). An older browser would block the button; Ctrl+P still works.
- `style-src 'unsafe-inline'` stays, because React uses `style=""` attributes. It allows inline styles, not scripts.
- HSTS has no `includeSubDomains` or `preload` on purpose; add them only when every subdomain is HTTPS.
- Server error pages (500) come from outside the middleware and carry only the older `X-Content-Type-Options` where set; they hold no app content.
- `Referrer-Policy: no-referrer` also hides the referrer from Google Fonts. Harmless.
- Not changed: the generated pages still contain their inline `onclick="window.print()"`; the policy allows exactly that one handler by hash.
- Frontend `node_modules` in `frontend/` still has the old react-router (see AUD-04 report: run `npm ci` before building).
