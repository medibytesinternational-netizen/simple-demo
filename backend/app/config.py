import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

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
    demo_user: str = "Dr. Meera Shah"
    demo_role: str = "Attending physician"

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
