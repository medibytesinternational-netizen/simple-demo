import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from .dates import parse_hospital_datetime

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _bool(value: str | None) -> bool:
    return (value or "").lower() in {"1", "true", "yes", "on"}


def _positive_float(value: str | None, default: float) -> float:
    try:
        parsed = float(value or default)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


# The local frontend dev and preview servers. Allowed only while MEDIBYTES_ALLOWED_ORIGINS is unset (SEC-08).
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:4173", "http://127.0.0.1:4173")


def _origin(value: str) -> str | None:
    """``value`` as browsers send it in Origin (scheme://host[:port], default port left out), or None."""
    try:
        parts = urlsplit(value.strip().lower().rstrip("/"))
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname or parts.path or parts.query
        or parts.fragment or parts.username is not None or parts.password is not None
    ):
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def _allowed_origins(raw: str | None) -> tuple[str, ...]:
    """Unset or empty: development, the local dev servers only. Set: exactly the valid configured origins;
    invalid entries are dropped with a warning and the dev servers are never added (fail closed)."""
    if not (raw or "").strip():
        return DEV_ORIGINS
    origins: list[str] = []
    for entry in filter(None, (part.strip() for part in raw.split(","))):
        origin = _origin(entry)
        if origin is None:
            logging.getLogger("medibytes.config").warning("Ignoring invalid MEDIBYTES_ALLOWED_ORIGINS entry: %r", entry)
        elif origin not in origins:
            origins.append(origin)
    return tuple(origins)


def _demo_datetime() -> datetime:
    return parse_hospital_datetime(os.getenv("DEMO_NOW", "2026-10-20T09:00:00")) or datetime(2026, 10, 20, 9)


@dataclass(frozen=True)
class Settings:
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o")
    hf_token: str = os.getenv("HF_TOKEN", "")
    hf_model: str = os.getenv("HF_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash:fastest")
    llm_provider: str = os.getenv("LLM_PROVIDER", "auto").lower()
    llm_mode: str = os.getenv("LLM_MODE", "auto").lower()
    # "real": every record is stamped with the actual current time (local wall clock).
    # "demo": the fixed scenario clock starting at demo_now (tests use this so they repeat exactly).
    clock_mode: str = os.getenv("MEDIBYTES_CLOCK", "real").lower()
    demo_now: datetime = _demo_datetime()
    database_url: str = os.getenv(
        "DATABASE_URL", f"sqlite:///{(BASE_DIR / 'medibytes.db').as_posix()}"
    )
    uploads_dir: Path = Path(os.getenv("UPLOADS_DIR", BASE_DIR / "uploads"))
    medibytes_base_url: str = os.getenv(
        "MEDIBYTES_BASE_URL", "https://product-production-b091.up.railway.app"
    )
    medibytes_timeout_seconds: float = _positive_float(os.getenv("MEDIBYTES_TIMEOUT_SECONDS"), 120.0)
    # Hospital system link (SEC-04). The SHA-256 (hex) of the key it sends in X-System-Key; the key
    # itself is never stored here. Empty or malformed: the integration routes refuse every request.
    integration_key_sha256: str = os.getenv("MEDIBYTES_INTEGRATION_KEY_SHA256", "").strip().lower()
    # Feed names the link may send as `system` on POST /api/ingest/fhir (comma-separated, exact match).
    # Empty: every HTTP ingest is refused.
    integration_systems: tuple[str, ...] = tuple(
        name.strip() for name in os.getenv("MEDIBYTES_INTEGRATION_SYSTEMS", "").split(",") if name.strip()
    )
    # SEC-07: demo-only routes (/demo/reset, /demo/status) answer only when this is on. Off by default;
    # a missing or unrecognised value is off (only 1/true/yes/on turn it on).
    demo_mode: bool = _bool(os.getenv("MEDIBYTES_DEMO"))
    # SEC-08: browser origins allowed to make state-changing requests (and to read responses through CORS).
    allowed_origins: tuple[str, ...] = _allowed_origins(os.getenv("MEDIBYTES_ALLOWED_ORIGINS"))
    # SEC-16: the interactive API docs and schema (/docs, /redoc, /openapi.json). Off unless set to 1/true/yes/on.
    api_docs: bool = _bool(os.getenv("MEDIBYTES_API_DOCS"))
    # SEC-01: "development" only when set exactly; unset or anything else is production (Secure cookie,
    # no demo sign-in, and the app refuses to start with MEDIBYTES_DEMO on).
    environment: str = "development" if os.getenv("MEDIBYTES_ENV", "").strip().lower() == "development" else "production"
    demo_user: str = "Dr. Meera Shah"
    demo_role: str = "Attending physician"

    @property
    def production(self) -> bool:
        return self.environment != "development"

    @property
    def demo_login(self) -> bool:
        """Quick demo sign-in (and the demo staff accounts): only MEDIBYTES_DEMO on in development."""
        return self.demo_mode and not self.production

    @property
    def live_llm(self) -> bool:
        if self.llm_mode == "cached":
            return False
        if self.active_llm_provider == "huggingface":
            return bool(self.hf_token)
        return bool(self.openai_api_key)

    @property
    def active_llm_provider(self) -> str:
        if self.llm_provider in {"openai", "huggingface"}:
            return self.llm_provider
        return "huggingface" if self.hf_token and not self.openai_api_key else "openai"

    @property
    def active_model(self) -> str:
        return self.hf_model if self.active_llm_provider == "huggingface" else self.openai_model

    @property
    def effective_llm_mode(self) -> str:
        return "live" if self.live_llm else "cached"


settings = Settings()
settings.uploads_dir.mkdir(parents=True, exist_ok=True)
