from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import background, clock, config
from .api import router
from .db import SessionLocal, init_db
from .seed import ensure_seed, latest_recorded_time
from .services import identity
from .services.credits import CreditsExhausted
from .services.llm import DraftGenerationError
from .services.timeline import EncounterLocked


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        ensure_seed(db)
        clock.resume_after(latest_recorded_time(db))
    finally:
        db.close()
    tasks = background.start()
    try:
        yield
    finally:
        await background.stop(tasks)


app = FastAPI(title="MediBytes ARD Demo", version="1.0.0", lifespan=lifespan)
app.include_router(router)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def identity_middleware(request: Request, call_next):
    """Read who is acting and which patient is open from the headers the browser sends."""
    try:
        tokens = identity.set_context(request.headers.get("x-user-id"), request.headers.get("x-patient-id"))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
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


# Registered last, so it is the outermost layer: every response, the 403 above included, passes through it.
# An allowed origin can read its refusals; any other origin gets no Access-Control-Allow-Origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(config.settings.allowed_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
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


FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if FRONTEND_DIST.exists():
    register_frontend(app, FRONTEND_DIST)
