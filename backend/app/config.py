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


def _positive_int(value: str | None, default: int) -> int:
    try:
        parsed = int(value or default)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _database_url() -> str:
    """Normalize PostgreSQL URLs to the explicit psycopg 3 SQLAlchemy driver."""
    value = os.getenv("DATABASE_URL")
    if not value:
        return f"sqlite:///{(BASE_DIR / 'medibytes.db').as_posix()}"
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value[len("postgres://") :]
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://") :]
    return value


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
    database_url: str = _database_url()
    database_pool_size: int = _positive_int(os.getenv("DATABASE_POOL_SIZE"), 5)
    database_max_overflow: int = _positive_int(os.getenv("DATABASE_MAX_OVERFLOW"), 10)
    tenant_id: str = os.getenv("TENANT_ID", "demo_hospital")
    clinical_pg_schema: bool = _bool(
        os.getenv("CLINICAL_PG_SCHEMA", str(_database_url().startswith("postgresql+psycopg://")))
    )
    # Files live in the database (stored_files). This folder is only read once, at start-up, to import
    # files saved there before that change (services/file_store.import_uploads_dir).
    uploads_dir: Path = Path(os.getenv("UPLOADS_DIR", BASE_DIR / "uploads"))
    medibytes_base_url: str = os.getenv(
        "MEDIBYTES_BASE_URL", "https://product-production-b091.up.railway.app"
    )
    medibytes_api_key: str = os.getenv("MEDIBYTES_API_KEY", "").strip()
    medibytes_timeout_seconds: float = _positive_float(os.getenv("MEDIBYTES_TIMEOUT_SECONDS"), 120.0)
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
