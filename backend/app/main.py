from __future__ import annotations

import base64
import hashlib
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import background, clock, config
from .api import router
from .db import SessionLocal, init_db
from .seed import ensure_seed, latest_recorded_time
from .services import auth, identity
from .services.credits import CreditsExhausted
from .services.llm import DRAFT_FAILED_MESSAGE, DraftGenerationError
from .services.timeline import EncounterLocked


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.settings.production and config.settings.demo_mode:
        # SEC-01: demo mode in production would bring back demo sign-in; refuse to start instead.
        raise RuntimeError("MEDIBYTES_DEMO is on but MEDIBYTES_ENV is not 'development'. Turn one of them off.")
    init_db()
    db = SessionLocal()
    tokens = identity.set_context(identity.SCHEDULER, None)  # startup seeding acts as the system, not a person
    try:
        auth.seed_demo_accounts(db)
        ensure_seed(db)
        clock.resume_after(latest_recorded_time(db))
    finally:
        identity.reset_context(tokens)
        db.close()
    tasks = background.start()
    try:
        yield
    finally:
        await background.stop(tasks)


_docs = config.settings.api_docs  # SEC-16: no public API docs unless MEDIBYTES_API_DOCS is on
app = FastAPI(
    title="MediBytes ARD Demo", version="1.0.0", lifespan=lifespan,
    docs_url="/docs" if _docs else None, redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)
app.include_router(router)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# SEC-12: the largest legitimate body is a 25 MB recording; 1 MB more covers the multipart framing.
MAX_BODY_BYTES = 26 * 1024 * 1024
# SEC-14: sent on every response unless the route set its own. No script CSP yet (see the security report).
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'",
    "Referrer-Policy": "no-referrer",
}


class BodyLimit:
    """SEC-12: refuse a request body over MAX_BODY_BYTES (413) before the form parser buffers it, whether
    the client declares its length or streams it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            return await JSONResponse(status_code=413, content={"detail": "Request body too large"})(scope, receive, send)
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise HTTPException(413, "Request body too large")  # FastAPI re-raises this from body parsing
            return message

        await self.app(scope, limited_receive, send)


app.add_middleware(BodyLimit)  # registered first, so it runs innermost: CSRF and identity refuse before any body is read


# SEC-01: the only /api paths answered without a session. The hospital system link's routes (every
# require("ingest") route) prove themselves with its key instead (SEC-04); demo sign-in exists only in
# development with MEDIBYTES_DEMO on.
PUBLIC_API = {"/api/health", "/api/auth/login", "/api/auth/logout", "/api/auth/demo-users", "/api/auth/demo-login"}
SYSTEM_KEY_API = ("/api/ingest/",)  # every route under this prefix is a link route
SYSTEM_KEY_PATHS = {"/api/integrations/outbox/retry"}  # exact paths only (G4): nothing nested under them


def system_key_path(path: str) -> bool:
    """True for the hospital link's routes, which prove themselves with the system key, not a session."""
    return path.startswith(SYSTEM_KEY_API) or path in SYSTEM_KEY_PATHS


@app.middleware("http")
async def identity_middleware(request: Request, call_next):
    """Who is acting comes from the session cookie only (X-User-Id is ignored); which patient is open
    comes from X-Patient-Id. Any other /api request without a valid session is refused with 401."""
    path = request.url.path
    with SessionLocal() as db:
        user = auth.session_user(db, request.cookies.get(auth.COOKIE))
    if (user is None and path.startswith("/api/") and path not in PUBLIC_API
            and not system_key_path(path)):
        return JSONResponse(status_code=401, content={"detail": "Sign in required."})
    tokens = identity.set_context(user, request.headers.get("x-patient-id"))
    try:
        return await call_next(request)
    finally:
        identity.reset_context(tokens)


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    """SEC-08: a state-changing request must carry X-MediBytes-Client: web, which a cross-site page cannot
    send without a CORS preflight, and an Origin, when the browser sends one, must be an allowed origin.
    No request header other than Origin decides this (Host and X-Forwarded-* are not trusted)."""
    if request.method in UNSAFE_METHODS:
        origin = request.headers.get("origin")
        if request.headers.get("x-medibytes-client") != "web" or (
            origin is not None and origin not in config.settings.allowed_origins
        ):
            return JSONResponse(status_code=403, content={"detail": "Cross-site request refused"})
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


# Registered last, so it is the outermost layer: every response, the 403 above included, passes through it.
# An allowed origin can read its refusals; any other origin gets no Access-Control-Allow-Origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(config.settings.allowed_origins),
    allow_credentials=True,
    # SEC-20: only what the app and the hospital link actually send.
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-Patient-Id", "X-MediBytes-Client", "X-System-Id", "X-System-Key"],
)


APP_DIR = Path(__file__).resolve().parent


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    """400 with the message when the app raised it (its messages are written for users); a ValueError from
    a library (a parser, a driver) may carry internal detail, so it is logged and a plain message returned (SEC-15)."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    if tb is not None and Path(tb.tb_frame.f_code.co_filename).resolve().is_relative_to(APP_DIR):
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    logging.getLogger("medibytes.errors").warning("Unhandled ValueError on %s: %r", request.url.path, exc)
    return JSONResponse(status_code=400, content={"detail": "The request could not be processed."})


@app.exception_handler(EncounterLocked)
async def encounter_locked_handler(request: Request, exc: EncounterLocked):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(CreditsExhausted)
async def credits_exhausted_handler(request: Request, exc: CreditsExhausted):
    return JSONResponse(status_code=402, content={"detail": str(exc)})


@app.exception_handler(DraftGenerationError)
async def draft_generation_handler(request: Request, exc: DraftGenerationError):
    logging.getLogger("medibytes.llm").warning("Draft generation failed (llm call %s): %s", exc.llm_call_id, exc)
    return JSONResponse(status_code=502, content={"detail": DRAFT_FAILED_MESSAGE})


@app.get("/api/health")
def health():
    return {"ok": True, "product": "MediBytes ARD"}


def frontend_file(root: Path, full_path: str) -> Path:
    """The file to serve for `full_path`: a real file inside `root`, otherwise `root/index.html`.

    `root` must already be resolved. The path is resolved before the check, so `..`, encoded
    separators, absolute paths, drive letters and symbolic links cannot reach a file outside `root`.
    """
    try:
        candidate = (root / full_path).resolve()
    except (OSError, RuntimeError, ValueError):  # e.g. an embedded NUL byte or a symlink loop
        return root / "index.html"
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return root / "index.html"


def register_frontend(app: FastAPI, dist: Path) -> None:
    """Serve the built frontend: static assets, real files inside `dist`, otherwise index.html."""
    root = dist.resolve()
    app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        return FileResponse(frontend_file(root, full_path))


def _sha256_source(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


def report_only_csp(index_html: Path) -> str:
    """SEC-14: the strict policy the app is meant to meet, sent as Report-Only until it is checked in a
    browser (violations appear in the console; nothing is blocked). Inline scripts are allowed only by hash:
    the theme script in the served index.html (hashed from the file itself, so line endings match) and the
    print pages' onclick="window.print()" handler."""
    try:
        html = index_html.read_bytes().decode("utf-8")
    except OSError:
        html = ""
    scripts = " ".join(_sha256_source(s) for s in re.findall(r"<script>(.*?)</script>", html, re.S))
    return (
        f"default-src 'self'; script-src 'self' {scripts} 'unsafe-hashes' {_sha256_source('window.print()')}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; media-src 'self' blob:; frame-src 'self' blob:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    ).replace("  ", " ")


FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
SECURITY_HEADERS["Content-Security-Policy-Report-Only"] = report_only_csp(FRONTEND_DIST / "index.html")
if config.settings.production:  # production already needs HTTPS: its session cookie is Secure-only
    SECURITY_HEADERS["Strict-Transport-Security"] = "max-age=31536000"
if FRONTEND_DIST.exists():
    register_frontend(app, FRONTEND_DIST)
