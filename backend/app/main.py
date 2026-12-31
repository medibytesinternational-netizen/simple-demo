from __future__ import annotations

import logging
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.routing import compile_path
from starlette.middleware.sessions import SessionMiddleware

from . import background, clock
from .api import router
from .routes import MODULE_ROUTERS
from .errors import GENERIC_ERROR, UserFacingError
from .request_limits import BodyLimitMiddleware
from .security_headers import API_CACHE_CONTROL, security_headers
from . import local_demo
from .config import security_notices, settings, startup_problems
from .db import SessionLocal, init_db
from .seed import ensure_seed, latest_recorded_time
from .services import auth, identity
from .services.credits import CreditsExhausted
from .services.file_crypto import StorageError
from .services.llm import DraftGenerationError
from .services.timeline import EncounterLocked


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        ensure_seed(db)
        clock.resume_after(latest_recorded_time(db))
        auth.delete_ended_sessions(db)
    finally:
        db.close()
    tasks = background.start()
    try:
        yield
    finally:
        await background.stop(tasks)


# The interactive API documentation lists every route and field; it is for development only (AUD-19).
_DOCS = {} if settings.medibytes_env != "production" else {"docs_url": None, "redoc_url": None, "openapi_url": None}
app = FastAPI(title="MediBytes ARD Demo", version="1.0.0", lifespan=lifespan, **_DOCS)
app.include_router(router)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """Give the request a random id and remember its method and path for the audit trail. It wraps every route,
    sign-in and sign-out included."""
    token = identity.set_request_context(request.method, request.url.path, request.scope)
    try:
        return await call_next(request)
    finally:
        identity.reset_request_context(token)


@app.middleware("http")
async def identity_middleware(request: Request, call_next):
    """Set who is acting and which patient is open for this request.

    The acting user comes from the signed sign-in cookie, checked against its user_sessions row on
    every request (services/auth.py). Only the test harness (MEDIBYTES_ENV=test)
    may name one with X-User-Id. Fail closed: an API request with no signed-in user is refused with
    401, never run as a default user. The exceptions are the health check, sign-in and sign-out,
    CORS preflights, and the hospital system link (X-System-Id with X-System-Secret).
    """
    patient_id = request.headers.get("x-patient-id")
    system_id = request.headers.get(identity.SYSTEM_ACTOR_HEADER)
    active = request.headers.get(BACKGROUND_HEADER) != "1"
    user_id = await run_in_threadpool(_session_user, request.session, active) if request.session else None
    signed_in = user_id is not None
    if "sid" in request.session and not signed_in:
        request.session.clear()  # unknown, expired, revoked or for another hospital: the cookie is removed
    if signed_in and user_id not in identity.DIRECTORY:
        request.session.clear()  # deactivated or removed since sign-in
        return JSONResponse(status_code=401, content={"detail": identity.NO_ACTOR})
    if not signed_in and settings.medibytes_env == "test":
        user_id = request.headers.get("x-user-id")
    # A cookie is sent by the browser on its own; a custom header is not, so writes need one (CSRF).
    if (signed_in or request.url.path in PUBLIC_API_PATHS) and not _csrf_ok(request):
        return JSONResponse(status_code=403, content={"detail": f"Missing {CSRF_HEADER} header"})
    try:
        if user_id:
            tokens = identity.set_context(user_id, patient_id)
        elif system_id in identity.SYSTEM_ACTORS and _is_system_route(request):
            if not identity.system_secret_ok(request):
                return JSONResponse(status_code=401, content={"detail": "Missing or incorrect X-System-Secret"})
            tokens = identity.set_system_context(system_id, patient_id)
        elif _needs_actor(request):
            return JSONResponse(status_code=401, content={"detail": identity.NO_ACTOR})
        else:
            tokens = identity.set_context(None, patient_id)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"detail": _error_text(exc)})
    try:
        response = await call_next(request)
    finally:
        identity.reset_context(tokens)
    # Browsers must not guess a file's type: an upload served as data cannot be run as a page.
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _session_user(session: dict, active: bool) -> str | None:
    with SessionLocal() as db:
        return auth.session_user_id(db, session, active)


# Sent by the app's own pages on a request made while nobody has used the page for a minute (a background refresh).
# Such a request is checked like any other but does not keep the session from going idle. It can only withhold
# activity, never add it, so trusting the browser's word here cannot extend a session.
BACKGROUND_HEADER = "X-MediBytes-Background"


CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "MediBytes"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _csrf_ok(request: Request) -> bool:
    return request.method in SAFE_METHODS or request.headers.get(CSRF_HEADER) == CSRF_VALUE


# /auth/login/mfa finishes a sign-in whose password was right (the pending step is in the signed cookie, see
# routes/auth.py), as do the two /auth/login/passkey steps (Phase 3 D); /auth/reset sets a password with an
# Admin-issued code. None has a signed-in user yet.
PUBLIC_API_PATHS = {"/api/health", "/api/auth/login", "/api/auth/login/mfa", "/api/auth/logout", "/api/auth/demo",
                    "/api/auth/reset", "/api/auth/login/passkey/options", "/api/auth/login/passkey"}


def _needs_actor(request: Request) -> bool:
    path = request.url.path
    return path.startswith("/api/") and path not in PUBLIC_API_PATHS and request.method != "OPTIONS"


_system_route_paths: list | None = None


def _is_system_route(request: Request) -> bool:
    """True for the routes only the system link may call (their ``require`` action is system-only).

    X-System-Id is a fixed public id, not a secret, so it must not open any other route.
    """
    global _system_route_paths
    if _system_route_paths is None:
        # The feature routers are read as written: a route's path there lacks only the /api prefix.
        _system_route_paths = [
            compile_path(router.prefix + route.path)[0]
            for module_router in MODULE_ROUTERS
            for route in module_router.routes
            if isinstance(route, APIRoute)
            and any(getattr(dep.call, "system_only", False) for dep in route.dependant.dependencies)
        ]
    return any(pattern.match(request.url.path) for pattern in _system_route_paths)


class AccessLogPrivacy(logging.Filter):
    """The web server's access log keeps method, path and status only: no client address (no IP is stored), no query
    string, and every identifier after /patients/, /recent-patients/ or /break-glass/ masked, so it never says who
    opened which patient (test_closure_privacy_logging checks every route with a {patient_id})."""

    _ID_AFTER = re.compile(r"(/(?:patients|recent-patients|break-glass)/)(?!new\b)[^/]+")

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:  # uvicorn: client, method, path with query, HTTP version, status
            path = self._ID_AFTER.sub(r"\1{id}", str(args[2]).split("?", 1)[0])
            record.args = ("-", args[1], path, args[3], args[4])
        return True


logging.getLogger("uvicorn.access").addFilter(AccessLogPrivacy())

# Fail closed on an unsafe configuration: unknown environment, test mode outside the tests, or
# production without its secrets. Checked at import, so the server never starts with it.
_problems = startup_problems(settings, under_pytest="pytest" in sys.modules)
if _problems:
    raise RuntimeError("Refusing to start:\n- " + "\n- ".join(_problems))
for _notice in security_notices(settings):
    logging.getLogger("medibytes.startup").warning(_notice)
if settings.outside_ai_notice():
    logging.getLogger("medibytes.startup").warning(settings.outside_ai_notice())
if settings.local_demo_login:  # said once at start-up, so nobody wonders why the one-click sign-in is (not) there
    _why_off = local_demo.environment_problem(settings)
    logging.getLogger("medibytes.startup").warning(
        f"LOCAL_DEMO_LOGIN is OFF: {_why_off}" if _why_off else "LOCAL DEMO SIGN-IN IS ON: anyone on this computer can sign in as any of the four demo roles without a password. Development only; use synthetic data."
    )

# Added after the identity middleware so it wraps it: the session is read before identity runs.
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.SIGNING_KEY,
    session_cookie=auth.SESSION_COOKIE,
    path="/",  # required by the __Host- prefix in production; no domain is ever set
    max_age=settings.session_max_age_seconds,
    same_site="strict",
    https_only=auth.SECURE_COOKIES,
)


# Inside the security headers (so a 413 carries them) and outside the session and sign-in checks.
app.add_middleware(BodyLimitMiddleware)

_SECURITY_HEADERS = security_headers(production=settings.medibytes_env == "production")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Outside everything but CORS, so refusals (401, 403, 400) and static files carry the headers too."""
    response = await call_next(request)
    for name, value in _SECURITY_HEADERS.items():
        response.headers[name] = value
    if request.url.path.startswith("/api/"):
        # Every API answer may hold patient data: never kept in the browser or a proxy cache. The app's own files
        # (outside /api/) keep normal caching.
        response.headers["Cache-Control"] = API_CACHE_CONTROL
    return response


# Added last so it is outermost: refusals from the layers inside it (401, 403, 413) carry the CORS headers too,
# and the browser shows the real error instead of a CORS failure.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


_log = logging.getLogger("medibytes.errors")


def _error_text(exc: ValueError) -> str:
    """A message written for the user is shown as written. Any other ValueError may come from a library or a
    parsing mistake and carry internal detail or data: the user gets a fixed message and the log gets the class (AUD-21)."""
    if isinstance(exc, UserFacingError):
        return str(exc)
    _log.warning("Unexpected %s answered with the fixed message", exc.__class__.__name__)
    return GENERIC_ERROR


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": _error_text(exc)})


@app.exception_handler(EncounterLocked)
async def encounter_locked_handler(request: Request, exc: EncounterLocked):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(CreditsExhausted)
async def credits_exhausted_handler(request: Request, exc: CreditsExhausted):
    return JSONResponse(status_code=402, content={"detail": str(exc)})


@app.exception_handler(DraftGenerationError)
async def draft_generation_handler(request: Request, exc: DraftGenerationError):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(StorageError)
async def storage_error_handler(request: Request, exc: StorageError):
    # A file that cannot be proven intact is never served. The message names the problem, never content or keys.
    return JSONResponse(status_code=500, content={"detail": f"The file could not be read or saved safely. {exc}."})


@app.get("/api/health")
def health():
    return {"ok": True, "product": "MediBytes ARD"}


FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def frontend_file(dist: Path, requested: str) -> Path:
    """The file to serve for a requested path: a real file inside ``dist``, else the app's index page.

    The path is resolved first, so ``..``, an absolute path, a backslash and a symlink are all followed to where
    they really point, and the file is served only if that is still inside ``dist``. The route is public (it
    sits outside /api/), so nothing outside ``dist`` may ever be reachable through it."""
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
