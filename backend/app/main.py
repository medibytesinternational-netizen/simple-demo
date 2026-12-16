from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import background, clock
from .api import router
from .config import settings, startup_problems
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


app = FastAPI(title="MediBytes ARD Demo", version="1.0.0", lifespan=lifespan)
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
app.include_router(router)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """Give the request a random id and remember its method and path for the audit trail. It wraps every route,
    sign-in and sign-out included."""
    token = identity.set_request_context(request.method, request.url.path)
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
    user_id = await run_in_threadpool(_session_user, request.session) if request.session else None
    signed_in = user_id is not None
    if request.session and not signed_in:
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
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    try:
        response = await call_next(request)
    finally:
        identity.reset_context(tokens)
    # Browsers must not guess a file's type: an upload served as data cannot be run as a page.
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _session_user(session: dict) -> str | None:
    with SessionLocal() as db:
        return auth.session_user_id(db, session)


CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "MediBytes"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _csrf_ok(request: Request) -> bool:
    return request.method in SAFE_METHODS or request.headers.get(CSRF_HEADER) == CSRF_VALUE


PUBLIC_API_PATHS = {"/api/health", "/api/auth/login", "/api/auth/logout"}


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
        _system_route_paths = [
            route.path_regex
            for route in app.routes
            if isinstance(route, APIRoute)
            and any(getattr(dep.call, "system_only", False) for dep in route.dependant.dependencies)
        ]
    return any(pattern.match(request.url.path) for pattern in _system_route_paths)


# Fail closed on an unsafe configuration: unknown environment, test mode outside the tests, or
# production without its secrets. Checked at import, so the server never starts with it.
_problems = startup_problems(settings, under_pytest="pytest" in sys.modules)
if _problems:
    raise RuntimeError("Refusing to start:\n- " + "\n- ".join(_problems))

# Added after the identity middleware so it wraps it: the session is read before identity runs.
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.SIGNING_KEY,
    session_cookie="mb_session",
    max_age=settings.session_max_age_seconds,
    same_site="strict",
    https_only=settings.medibytes_env == "production",
)


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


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
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        candidate = FRONTEND_DIST / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
