# AUD-01 remediation: unauthenticated file read in the page-serving route

Date: 16 Dec 2026 · Branch `feat/admin-tabs` · Baseline `caf1144` · Audit: `MEDIBYTES-SECURITY-AUDIT-2026-12-16.md`
Scope: AUD-01 only. Nothing committed, pushed or staged. No other audit finding was touched.

## 1. Summary
The route that serves the React app also served any file on the server that the process could read, to anyone, without signing in. It now resolves every requested path first and serves a file only if it is really inside `frontend/dist`. Anything else gets the app's index page, as an unknown page did before.

Status: **fixed in the working tree and tested. Not deployed.** The running service stays exposed until this is committed, pushed and redeployed (section 8).

## 2. Root cause
`backend/app/main.py` (before, lines 206-215):

```python
@app.get("/{full_path:path}")
def spa(full_path: str):
    candidate = FRONTEND_DIST / full_path
    if candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(FRONTEND_DIST / "index.html")
```

1. `full_path` is joined to the folder and never checked. `..` segments, backslashes and absolute paths reach outside it.
2. The route is not under `/api/`, so the sign-in check (`_needs_actor`, `main.py`) does not apply. Anyone could call it.
3. Servers pass `..` through unchanged (uvicorn decodes `%2f` but does not tidy dot segments); browsers tidy them, `curl --path-as-is` does not.
4. `Path("dist") / "/abs/file"` is `/abs/file`: a request that arrives as an absolute path would also replace the folder.

Inspected callers: the route is defined only in `main.py`; `FRONTEND_DIST` is used nowhere else (grep of `backend/app` and `backend/tests`). No test touched the route.

## 3. Reproduction (harmless files only)
- **Real server, earlier in the audit:** `curl --path-as-is http://127.0.0.1:<port>/../../README.md` and the `%2f` form returned the repo README (34,113 bytes). A normal `/README.md` returned the 1,222-byte index page.
- **Old logic on a throwaway folder** (`tmp/site/dist` with harmless sibling files, old code copied verbatim): `/../secret_sibling.txt`, `/../../outside.txt` and `/..\secret_sibling.txt` returned the outside files. The `//absolute` form fell back to the index on this Windows machine.
- **The new tests run against the old logic fail:** 16 failed, 28 passed (the old logic still passes the legitimate-request tests).

## 4. The change
File: `backend/app/main.py` (+26 / -7). No other source file changed.

```python
def frontend_file(dist: Path, requested: str) -> Path:
    root = dist.resolve()
    try:
        candidate = (root / requested).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    except (OSError, ValueError):  # a NUL byte, or a path the system cannot read
        pass
    return root / "index.html"

def mount_frontend(application: FastAPI, dist: Path) -> None:
    application.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @application.get("/{full_path:path}")
    def spa(full_path: str):
        return FileResponse(frontend_file(dist, full_path))

if FRONTEND_DIST.exists():
    mount_frontend(app, FRONTEND_DIST)
```

- `resolve()` follows `..`, absolute paths, backslashes (on Windows) and symlinks to where they truly point; `is_relative_to(root)` then refuses anything that ended up outside. Symlinks inside the folder that stay inside still work.
- A NUL byte or over-long name raises inside the file calls; it now returns the index page instead of a 500.
- The route was moved into `mount_frontend(...)` only so a test can build it on a temporary folder. Behaviour for legitimate requests is the same: a real file is served, `/assets` is still the same static mount, every other path returns the index page (React Router).
- Response for an attempted escape is **200 with the index page**, not 404, to match how unknown pages already behave.

## 5. Tests
New file `backend/tests/test_aud01_static_files.py` (47 tests, harmless temporary files only):
- Legitimate: a real file, an asset, `/`, `/dashboard`, a nested page, a directory name, a missing file.
- Traversal: `..` at several depths, mixed `assets/../..`, `./..`, backslash forms, `logo.txt/../..`, files named `.env` and `medibytes.db` placed outside the folder, an absolute path (three spellings), NUL bytes, a 5,000-character name, encoded dots (`%2e%2e`, `..%2f`).
- Symlinks: one out of the folder (file and directory) must not be followed; one that stays inside must still work; a symlinked frontend folder must still serve its files and still block `..`.
- Through a request sent with the path exactly as written (a client library would tidy `..` first), including `/assets/../../...` against the static mount, and without signing in.
- The real app, when `frontend/dist` exists: `/../../README.md`, `/../../backend/app/config.py`, `/../../Dockerfile`, `/..\..\README.md`, `/assets/../../README.md` and others return only the index page; `/` still works; `/api/patients` still answers 401.

## 6. Results (as run)
| Run | Result |
|---|---|
| New tests, new code (SQLite) | **44 passed, 3 skipped** |
| New tests against the old logic | 16 failed, 28 passed, 3 skipped (the bug is caught) |
| New tests + `test_phase1_security`, `test_phase2_auth`, `test_foundation`, `test_phase3_patient_access`, `test_role_permissions` | **438 passed, 6 skipped**, 0 failed |
| Real uvicorn on a spare port (lifespan off, no database), after the fix | `/../../README.md`, `/..%2f..%2fREADME.md`, `/..\..\README.md`, `//etc/passwd`, `/../../backend/app/config.py` all **200 with 1,222 bytes (the index page)**; `/`, `/dashboard` 200; `/assets/index-*.css` 200 (154,132 bytes); `/api/patients` 401 |
| Windows directory junction pointing outside the folder | blocked (index page); legitimate file served |

The 3 skipped are the symlink tests: this Windows account cannot create symlinks. The junction check above covers the same resolve step here, and the symlink tests will run on GitHub's Linux runner. I did **not** run the PostgreSQL or full suites: the change touches no database code.

## 7. Files changed
- `backend/app/main.py` (modified)
- `backend/tests/test_aud01_static_files.py` (new)
- This report, outside the repo.
`git status`: 1 modified, 1 untracked, 0 staged. Still on `feat/admin-tabs` at `caf1144`.

## 8. Remaining risks
1. **Not deployed.** Until this is committed, pushed and redeployed, the live service has the hole. I have no access to Railway and did not check what is deployed.
2. **Past exposure cannot be ruled out.** The old route left no audit entry. If the service was reachable from the internet, assume the SQLite file and any readable file may have been read. Decision for the team lead: whether to rotate `SESSION_SECRET`, `SYSTEM_LINK_SECRET`, the AI and transcription keys and the file-encryption key, and whether to treat patient data as exposed. Synthetic data only reduces the harm.
3. **Symlink tests unrun on Windows.** They run on Linux CI. Not yet confirmed on GitHub Actions.
4. **Related, not changed (other audit findings):** the container runs as root (AUD-19), `/docs` is public (AUD-19), there are no browser security headers (AUD-06), and the `/assets` static mount is Starlette's. I tested `/assets/../..` against it and it returned only the index or a refusal; Starlette 0.41.3 has open advisories (AUD-04), which this change does not address.
5. **Not tested:** the exact Railway layout (`/data/medibytes.db`), and a reverse proxy in front that might rewrite paths. The check is on the resolved path inside the app, so it does not depend on the proxy.
6. Escape attempts now return 200 (the index page). That hides probing from a simple status-code monitor; the old code did too.

Next step, when you approve: commit this fix on its own (or with the next audit fix) and push; then check the CI result.
