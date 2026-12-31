import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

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


def _non_negative_int(value: str | None, default: int) -> int:
    """Like _positive_int, but 0 is kept (it turns a rule off)."""
    try:
        parsed = int(value if value not in (None, "") else default)
        return parsed if parsed >= 0 else default
    except (TypeError, ValueError):
        return default


def _normalise_url(value: str) -> str:
    """Normalize PostgreSQL URLs to the explicit psycopg 3 SQLAlchemy driver."""
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value[len("postgres://") :]
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://") :]
    return value


def _database_url() -> str:
    value = os.getenv("DATABASE_URL")
    if not value:
        return f"sqlite:///{(BASE_DIR / 'medibytes.db').as_posix()}"
    return _normalise_url(value)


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
    # PostgreSQL only: the owner login that applies migrations at start-up. DATABASE_URL is then the
    # application login, which owns nothing and cannot bypass row-level security (db_roles.py).
    migration_database_url: str = _normalise_url(os.getenv("MIGRATION_DATABASE_URL", ""))
    # Production on SQLite is refused (SQLite has no row-level security, no separate logins, no enforced audit).
    # Setting this to 1 is the explicit statement that this deployment is a synthetic-data demo, never real patients.
    demo_sqlite_ok: bool = _bool(os.getenv("DEMO_SQLITE_OK", "0"))
    # AUD-16: in production, patient text, scans and audio are not sent to OpenAI, Hugging Face or the MediBytes
    # transcription service until this is set. Setting it states that the hospital has an agreement covering them.
    outside_ai_approved: bool = _bool(os.getenv("OUTSIDE_AI_APPROVED", "0"))
    # One-click sign-in as each of the four demo roles, for a developer's own computer only (local_demo.py checks
    # that MEDIBYTES_ENV=development, a local database, no hosting platform and a loopback request). Off by default.
    local_demo_login: bool = _bool(os.getenv("LOCAL_DEMO_LOGIN", "0"))
    database_pool_size: int = _positive_int(os.getenv("DATABASE_POOL_SIZE"), 5)
    database_max_overflow: int = _non_negative_int(os.getenv("DATABASE_MAX_OVERFLOW"), 10)  # 0: no overflow connections
    tenant_id: str = os.getenv("TENANT_ID", "demo_hospital")
    clinical_pg_schema: bool = _bool(
        os.getenv("CLINICAL_PG_SCHEMA", str(_database_url().startswith("postgresql+psycopg://")))
    )
    # Files live in the database (stored_files). This folder is only read once, at start-up, to import
    # files saved there before that change (services/file_store.import_uploads_dir).
    uploads_dir: Path = Path(os.getenv("UPLOADS_DIR", BASE_DIR / "uploads"))
    # Where file bytes live: "database" (default, today's behaviour), "filesystem" (development and tests only:
    # production refuses it, the host disk is ephemeral) or "s3" (any S3-compatible store). See services/file_store.py.
    storage_backend: str = os.getenv("STORAGE_BACKEND", "database").lower().strip()
    # Files smaller than this, and intake metadata, stay in the database whatever the backend.
    file_inline_max_bytes: int = _positive_int(os.getenv("FILE_INLINE_MAX_BYTES"), 64 * 1024)
    filesystem_root: Path = Path(os.getenv("FILESYSTEM_STORAGE_ROOT", BASE_DIR / "file_objects"))
    s3_endpoint_url: str = os.getenv("S3_ENDPOINT_URL", "").strip()
    s3_bucket: str = os.getenv("S3_BUCKET", "").strip()
    s3_region: str = os.getenv("S3_REGION", "us-east-1").strip()
    s3_access_key_id: str = os.getenv("S3_ACCESS_KEY_ID", "").strip()
    s3_secret_access_key: str = os.getenv("S3_SECRET_ACCESS_KEY", "").strip()
    # AES-256 master key (base64 of 32 random bytes) and its id; kept only in the environment, never in the
    # database or the repository. Old keys stay readable for rotation: FILE_ENCRYPTION_PREVIOUS_KEYS="id:base64,id:base64".
    file_encryption_key: str = os.getenv("FILE_ENCRYPTION_KEY", "").strip()
    file_encryption_key_id: str = os.getenv("FILE_ENCRYPTION_KEY_ID", "k1").strip()
    file_encryption_previous_keys: str = os.getenv("FILE_ENCRYPTION_PREVIOUS_KEYS", "").strip()
    medibytes_base_url: str = os.getenv(
        "MEDIBYTES_BASE_URL", "https://product-production-b091.up.railway.app"
    )
    medibytes_api_key: str = os.getenv("MEDIBYTES_API_KEY", "").strip()
    medibytes_timeout_seconds: float = _positive_float(os.getenv("MEDIBYTES_TIMEOUT_SECONDS"), 120.0)
    # System link: every X-System-Id request must carry a matching X-System-Secret. Unset = no system access.
    system_link_secret: str = os.getenv("SYSTEM_LINK_SECRET", "")
    # Deployment environment (case and spaces ignored): unset or "development", "production", or "test".
    # "production" requires both secrets, marks the cookie Secure and blocks demo reset. "test" lets
    # X-User-Id name the acting user and is refused outside the automated tests (startup_problems).
    medibytes_env: str = os.getenv("MEDIBYTES_ENV", "").lower().strip()
    # Signs the session and device cookies. Unset outside production: a random key per process, so sessions
    # and device cookies end on restart.
    session_secret: str = os.getenv("SESSION_SECRET", "")
    # Signs audit checkpoints (audit_chain.py). Kept in the deployment's environment, never in the database
    # or the repository: whoever holds it can sign a checkpoint, so it belongs with the administrator.
    audit_checkpoint_key: str = os.getenv("AUDIT_CHECKPOINT_KEY", "")
    session_max_age_seconds: int = _positive_int(os.getenv("SESSION_MAX_AGE_SECONDS"), 8 * 60 * 60)
    # A session with no user activity for this long is ended on the server (services/auth.session_user_id).
    # Provisional 30 minutes, pending the clinical lead's approval; the absolute limit above still applies.
    session_idle_seconds: int = _positive_int(os.getenv("SESSION_IDLE_SECONDS"), 30 * 60)
    # Sign-in throttling (services/login_limits.py). A policy choice: defaults pending the lead's approval.
    # Per account from browsers that never signed in as that person, and per trusted browser (device cookie).
    login_max_failures_per_account: int = _positive_int(os.getenv("LOGIN_MAX_FAILURES_PER_ACCOUNT"), 5)
    login_max_failures_per_device: int = _positive_int(os.getenv("LOGIN_MAX_FAILURES_PER_DEVICE"), 5)
    login_cooldown_seconds: int = _positive_int(os.getenv("LOGIN_COOLDOWN_SECONDS"), 60)
    login_max_concurrent_hashes: int = _positive_int(os.getenv("LOGIN_MAX_CONCURRENT_HASHES"), 4)
    # Suspicious-login alerts (services/security_alerts.py): log only, never block. PROVISIONAL defaults, pending the
    # lead's approval. A count of 0 turns that rule off.
    alert_account_failures: int = _non_negative_int(os.getenv("SECURITY_ALERT_ACCOUNT_FAILURES"), 10)
    alert_account_window_seconds: int = _positive_int(os.getenv("SECURITY_ALERT_ACCOUNT_WINDOW_SECONDS"), 15 * 60)
    alert_spray_names: int = _non_negative_int(os.getenv("SECURITY_ALERT_SPRAY_ACCOUNTS"), 20)
    alert_spray_window_seconds: int = _positive_int(os.getenv("SECURITY_ALERT_SPRAY_WINDOW_SECONDS"), 10 * 60)
    alert_mfa_failures: int = _non_negative_int(os.getenv("SECURITY_ALERT_MFA_FAILURES"), 5)
    alert_mfa_window_seconds: int = _positive_int(os.getenv("SECURITY_ALERT_MFA_WINDOW_SECONDS"), 10 * 60)
    # Unusual break-glass frequency (AZ-05): one person declaring N times in a window, log only. OFF (0) by default;
    # the agreed value (30 Dec 2026) is 3 in 24 hours, set per deployment. Every single declaration already alerts.
    alert_break_glass_count: int = _non_negative_int(os.getenv("SECURITY_ALERT_BREAK_GLASS_COUNT"), 0)
    alert_break_glass_window_seconds: int = _positive_int(os.getenv("SECURITY_ALERT_BREAK_GLASS_WINDOW_SECONDS"),
                                                          24 * 60 * 60)
    # Read-trail failures (N2): N failures to record a patient read within the window raise one alert per window,
    # written straight to the log with no database involved. PROVISIONAL (1 in 5 minutes): any gap in the trail is an
    # audit-integrity gap; 0 turns it off.
    alert_read_trail_failures: int = _non_negative_int(os.getenv("SECURITY_ALERT_READ_TRAIL_FAILURES"), 1)
    alert_read_trail_window_seconds: int = _positive_int(os.getenv("SECURITY_ALERT_READ_TRAIL_WINDOW_SECONDS"), 300)
    # Two-step sign-in with an authenticator app (services/mfa.py). off: nobody is asked. log: anyone who set it up is
    # asked; staff in MFA_REQUIRED_ROLES without it still sign in and a security event is written. enforce: staff in
    # those roles must use it, and set it up at their next sign-in. Roll out as Admin ("doctor"), then senior_doctor,
    # then the rest. The seeds are encrypted with MFA_ENCRYPTION_KEY (base64 of 32 random bytes), kept like
    # FILE_ENCRYPTION_KEY: environment only, with MFA_ENCRYPTION_PREVIOUS_KEYS="id:base64" for rotation.
    mfa_mode: str = os.getenv("MFA_MODE", "off").strip().lower()
    mfa_required_roles: frozenset = frozenset(r.strip() for r in os.getenv("MFA_REQUIRED_ROLES", "").split(",") if r.strip())
    mfa_encryption_key: str = os.getenv("MFA_ENCRYPTION_KEY", "").strip()
    mfa_encryption_key_id: str = os.getenv("MFA_ENCRYPTION_KEY_ID", "m1").strip()
    mfa_encryption_previous_keys: str = os.getenv("MFA_ENCRYPTION_PREVIOUS_KEYS", "").strip()
    # D-AZ-05: the last day (YYYY-MM-DD, hospital time) of MFA_MODE=log in production, at most MFA_LOG_MAX_DAYS ahead.
    # The first one is fixed in the database at the first production start (services/security_rollout.py) and cannot
    # be extended from here; from the next day MFA is enforced, without a restart.
    mfa_log_until: str = os.getenv("MFA_LOG_UNTIL", "").strip()
    # Pending the lead's decisions; the defaults keep today's behaviour. TOTP_ACCEPT_PREVIOUS_STEP=0 accepts the
    # current 30-second step only (ASVS 6.5.5). LEGACY_BACKUP_CODES_ACCEPTED=0 refuses backup codes issued before
    # they were raised to 120 bits (ASVS 6.5.2); their owners make new ones, or an Admin resets their factors.
    totp_accept_previous_step: bool = _bool(os.getenv("TOTP_ACCEPT_PREVIOUS_STEP", "1"))
    legacy_backup_codes_accepted: bool = _bool(os.getenv("LEGACY_BACKUP_CODES_ACCEPTED", "1"))
    # ASVS 6.4.1, 6.4.6: always on in production (set_password.bootstrap_refusal); elsewhere SET_PASSWORD_BOOTSTRAP_ONLY=1 limits
    # `python -m app.set_password` to the first Admin while nobody has a password yet; everyone else is then
    # onboarded with a reset code (in the app, or `python -m app.issue_reset_code`) and chooses their own password.
    set_password_bootstrap_only: bool = _bool(os.getenv("SET_PASSWORD_BOOTSTRAP_ONLY", "0"))
    # ASVS 6.4.4: an authenticator reset records how the person's identity was checked when the Admin (or operator)
    # gives it; MFA_RESET_REQUIRES_IDENTITY_CHECK=1 refuses a reset without it. Always required in production
    # (mfa.identity_check_problem); the note stays free text until the hospital approves a proofing procedure.
    mfa_reset_requires_identity_check: bool = _bool(os.getenv("MFA_RESET_REQUIRES_IDENTITY_CHECK", "0"))
    # A reset code alone signs in as anyone whose sign-in asks for no second factor, so an Admin may not issue one for
    # such a person: the server operator does (`python -m app.issue_reset_code`). 0 lets one Admin do it again.
    reset_code_requires_second_factor: bool = _bool(os.getenv("RESET_CODE_REQUIRES_SECOND_FACTOR") or "1")  # blank is on
    # In-app sign-in security notices to their owner (services/user_notices.py, ASVS 6.3.5, 6.3.7): off | on. Off until
    # the hospital approves the events and the wording.
    user_notices: str = os.getenv("USER_NOTICES", "off").strip().lower()
    # Known-breached passwords (services/breached_passwords.py): an offline, sorted file of SHA-1 hashes (the Have I
    # Been Pwned download format); nothing is sent anywhere. log: a match is accepted and a security event written.
    # enforce: a match is refused. Without a file there is nothing to compare, whatever the mode. Production refuses to
    # start without an approved, well-formed list of at least 3,000 entries in enforce mode (ASVS 6.2.4, 6.2.12).
    breached_passwords_mode: str = os.getenv("BREACHED_PASSWORDS_MODE", "log").strip().lower()
    breached_passwords_file: str = os.getenv("BREACHED_PASSWORDS_FILE", "").strip()
    # Context-specific words (ASVS 6.1.2, 6.2.11): words a new password may not be made of, comma separated, such as
    # the hospital's name, wards and departments; the hospital supplies them. The product name and the person's own
    # id and name are always checked (auth.check_password_policy).
    password_context_words: frozenset = frozenset(
        w.strip() for w in os.getenv("PASSWORD_CONTEXT_WORDS", "").split(",") if w.strip())
    # Passkeys as a second factor (services/passkeys.py), Phase 3 D. Off unless PASSKEYS_ENABLED; then the RP ID (the
    # approved host name) and the allowed origins must be set here: they are never read from a request. Start-up
    # refuses unsafe values. A passkey only works for the RP ID it was made for, so changing the domain later means
    # everyone registers their passkeys again.
    passkeys_enabled: bool = _bool(os.getenv("PASSKEYS_ENABLED", "0"))
    # Care-team access (services/care_team.py). off: not evaluated. log: every patient-record request by a role in
    # CARE_TEAM_ROLES is checked against assignments and break-glass, and would-be denials are recorded for review;
    # nobody is ever refused. There is no enforcing mode until the clinical lead approves it. PROVISIONAL values.
    care_team_mode: str = os.getenv("CARE_TEAM_MODE", "off").strip().lower()
    # D-AZ-14: password re-entry (within auth.REAUTH_SECONDS, 5 minutes) before signing a discharge summary or
    # ordering a medicine. off | on. OFF until clinical approval is recorded; the app already asks for the password.
    reauth_clinical_signing: str = os.getenv("REAUTH_CLINICAL_SIGNING", "off").strip().lower()
    care_team_roles: frozenset = frozenset(r.strip() for r in os.getenv("CARE_TEAM_ROLES", "senior_doctor,junior_doctor,nurse").split(",") if r.strip())
    break_glass_minutes: int = _positive_int(os.getenv("BREAK_GLASS_MINUTES"), 60)
    # Password pepper (services/password_pepper.py): the stored Argon2id hash is encrypted with this key (base64 of 32
    # bytes), kept like MFA_ENCRYPTION_KEY. Off while unset. REQUIRED refuses to start without the key.
    password_pepper_key: str = os.getenv("PASSWORD_PEPPER_KEY", "").strip()
    password_pepper_key_id: str = os.getenv("PASSWORD_PEPPER_KEY_ID", "p1").strip()
    password_pepper_previous_keys: str = os.getenv("PASSWORD_PEPPER_PREVIOUS_KEYS", "").strip()
    password_pepper_required: bool = _bool(os.getenv("PASSWORD_PEPPER_REQUIRED", "0"))
    webauthn_rp_id: str = os.getenv("WEBAUTHN_RP_ID", "").strip()
    webauthn_origins: str = os.getenv("WEBAUTHN_ORIGINS", "").strip()
    webauthn_rp_name: str = os.getenv("WEBAUTHN_RP_NAME", "MediBytes").strip() or "MediBytes"
    demo_user: str = "Dr. Meera Shah"
    demo_role: str = "Attending physician"

    @property
    def outside_ai_allowed(self) -> bool:
        return self.medibytes_env != "production" or self.outside_ai_approved

    def outside_ai_notice(self) -> str:
        """What is switched off, for the start-up log. Empty when nothing is held back. Names only, never a key."""
        configured = [
            name
            for name, value in (("OPENAI_API_KEY", self.openai_api_key), ("HF_TOKEN", self.hf_token), ("MEDIBYTES_API_KEY", self.medibytes_api_key))
            if value
        ]
        if self.outside_ai_allowed or not configured:
            return ""
        return (
            f"Outside AI services are OFF: {', '.join(configured)} is set but MEDIBYTES_ENV=production needs "
            "OUTSIDE_AI_APPROVED=1 (the hospital has an agreement for sending patient data to them). Notes use the built-in "
            "readers and audio transcription is refused."
        )

    @property
    def live_llm(self) -> bool:
        if self.llm_mode == "cached" or not self.outside_ai_allowed:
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

ENVIRONMENTS = ("", "development", "test", "production")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _remote_database(url: str) -> bool:
    """The URL names a database on another machine. SQLite and a local socket have no host."""
    if not url or url.startswith("sqlite"):
        return False
    try:
        host = make_url(url).host
    except Exception:
        return True  # unreadable: do not assume it is local
    return bool(host) and host not in LOCAL_HOSTS
STORAGE_BACKENDS = ("database", "filesystem", "s3")
ROLLOUT_MODES = ("off", "log", "enforce")
MIN_SECRET_LENGTH = 32
MFA_LOG_MAX_DAYS = 14  # D-AZ-05 (2026-12-29): the production observation period in MFA_MODE=log


def hospital_today() -> date:
    from .dates import HOSPITAL_TIMEZONE

    return datetime.now(HOSPITAL_TIMEZONE).date()


def mfa_log_deadline(config: Settings) -> date | None:
    """MFA_LOG_UNTIL as a date, None when unset; ValueError when it is not YYYY-MM-DD."""
    return date.fromisoformat(config.mfa_log_until) if config.mfa_log_until else None


def effective_mfa_mode(config: Settings, today: date, deadline: date | None = None) -> str:
    """The MFA mode in force today. In production, log lasts to the end of its deadline (the one the database fixed,
    passed by the caller, else MFA_LOG_UNTIL) and is enforce from the next day, without a restart; no readable
    deadline is enforce (fails closed). Development and test: MFA_MODE as set."""
    if config.medibytes_env != "production" or config.mfa_mode != "log":
        return config.mfa_mode
    if deadline is None:
        try:
            deadline = mfa_log_deadline(config)
        except ValueError:
            return "enforce"
    return "log" if deadline is not None and today <= deadline else "enforce"


def production_security_problems(config: Settings, today: date) -> list[str]:
    """Why production must not start, or an operator command must not run (D-AZ-05, D-AZ-07): MFA for every role,
    log mode only up to a deadline at most MFA_LOG_MAX_DAYS ahead, a valid MFA key, and in-app notices on. Names and
    dates only, never a key value. Empty outside production. The deadline fixed in the database is checked when the
    database is opened (services/security_rollout.establish)."""
    if config.medibytes_env != "production":
        return []
    from .services import file_crypto  # names only: never a key value
    from .services.identity import ROLE_LABELS

    problems = []
    if config.mfa_mode not in ("log", "enforce"):
        problems.append(f"MFA_MODE={config.mfa_mode!r} is refused in production: use log for at most {MFA_LOG_MAX_DAYS} "
                        "days (with MFA_LOG_UNTIL), then enforce")
    else:
        if missing := sorted(set(ROLE_LABELS) - config.mfa_required_roles):
            problems.append(f"MFA_REQUIRED_ROLES must name every role in production ({', '.join(ROLE_LABELS)}); "
                            f"it leaves out {', '.join(missing)}")
        problems.extend(file_crypto.key_problems(config.mfa_encryption_key, config.mfa_encryption_key_id,
                                                 config.mfa_encryption_previous_keys, "MFA_ENCRYPTION_KEY"))
    if config.mfa_mode == "log":
        try:
            until = mfa_log_deadline(config)
        except ValueError:
            problems.append("MFA_LOG_UNTIL is not a date: use YYYY-MM-DD")
        else:
            if until is None:
                problems.append(f"MFA_MODE=log in production needs MFA_LOG_UNTIL (YYYY-MM-DD), at most "
                                f"{MFA_LOG_MAX_DAYS} days ahead")
            elif until < today:
                problems.append(f"The MFA log period ended on {until}: set MFA_MODE=enforce")
            elif until > today + timedelta(days=MFA_LOG_MAX_DAYS):
                problems.append(f"MFA_LOG_UNTIL={until} is more than {MFA_LOG_MAX_DAYS} days ahead")
    if config.user_notices != "on":
        problems.append("USER_NOTICES must be on in production: staff are told about changes to their sign-in (D-AZ-07)")
    return problems


def startup_problems(config: Settings, under_pytest: bool) -> list[str]:
    """Reasons the app must not start with this configuration (names only, never secret values)."""
    problems = []
    if config.medibytes_env not in ENVIRONMENTS:
        problems.append(f"MEDIBYTES_ENV={config.medibytes_env!r} is not one of: development, test, production (or unset)")
    if not config.medibytes_env and (_remote_database(config.database_url) or _remote_database(config.migration_database_url)):
        # AUD-13: unset means the weakest mode (no Secure cookie, random session key, demo reset allowed).
        problems.append(
            "MEDIBYTES_ENV is not set but the database is not on this machine. Set MEDIBYTES_ENV=production "
            "for a real deployment, or MEDIBYTES_ENV=development to say this is a development setup"
        )
    if not config.medibytes_env:
        import os

        from .local_demo import HOSTED_ENV_VARS  # imported here: local_demo imports this module

        if hosted := [name for name in HOSTED_ENV_VARS if os.environ.get(name)]:
            # AUD-13 too: a hosting platform with its database on its own disk (SQLite) is just as real a deployment.
            problems.append(
                f"MEDIBYTES_ENV is not set but this is a hosting platform ({hosted[0]} is set). Set MEDIBYTES_ENV=production "
                "for a real deployment, or MEDIBYTES_ENV=development to say this is a development setup"
            )
    if config.storage_backend not in STORAGE_BACKENDS:
        problems.append(f"STORAGE_BACKEND={config.storage_backend!r} is not one of: {', '.join(STORAGE_BACKENDS)}")
    elif config.storage_backend != "database":
        if config.medibytes_env == "production" and config.storage_backend == "filesystem":
            problems.append("STORAGE_BACKEND=filesystem is for development and tests only: the production disk is ephemeral")
        if config.storage_backend == "s3":
            for name, value in (("S3_BUCKET", config.s3_bucket), ("S3_ACCESS_KEY_ID", config.s3_access_key_id),
                                ("S3_SECRET_ACCESS_KEY", config.s3_secret_access_key)):
                if not value:
                    problems.append(f"{name} must be set when STORAGE_BACKEND=s3")
        from .services import file_crypto  # names only: never a key value

        problems.extend(file_crypto.config_problems(config))
    for name, value in (("MFA_MODE", config.mfa_mode), ("BREACHED_PASSWORDS_MODE", config.breached_passwords_mode)):
        if value not in ROLLOUT_MODES:
            problems.append(f"{name}={value!r} is not one of: {', '.join(ROLLOUT_MODES)}")
    if config.mfa_mode != "off":
        from .services import file_crypto  # names only: never a key value

        problems.extend(file_crypto.key_problems(config.mfa_encryption_key, config.mfa_encryption_key_id,
                                                 config.mfa_encryption_previous_keys, "MFA_ENCRYPTION_KEY"))
    from .services.identity import ROLE_LABELS  # the server's role ids; the Admin's is "doctor"

    unknown = sorted(config.mfa_required_roles - ROLE_LABELS.keys())
    if unknown:
        problems.append(f"MFA_REQUIRED_ROLES has unknown role id(s) {', '.join(map(repr, unknown))}; use: "
                        f"{', '.join(ROLE_LABELS)} (the Admin role's id is 'doctor')")
    from .services.passkeys import config_problems as passkey_problems  # names and shapes only, never a secret

    problems.extend(passkey_problems(config))
    if config.user_notices not in ("off", "on"):
        problems.append(f"USER_NOTICES={config.user_notices!r} is not one of: off, on")
    if config.reauth_clinical_signing not in ("off", "on"):
        problems.append(f"REAUTH_CLINICAL_SIGNING={config.reauth_clinical_signing!r} is not one of: off, on")
    if config.care_team_mode not in ("off", "log"):
        problems.append("CARE_TEAM_MODE must be off or log (enforcement waits for the clinical lead's approval)")
    unknown_care = sorted(config.care_team_roles - set(ROLE_LABELS))
    if unknown_care:
        problems.append(f"CARE_TEAM_ROLES has unknown role id(s) {', '.join(map(repr, unknown_care))}")
    from .services.password_pepper import config_problems as pepper_problems  # names only, never a key

    problems.extend(pepper_problems(config))
    if config.breached_passwords_file and config.medibytes_env != "production" and not Path(config.breached_passwords_file).is_file():  # production: password_list_problems
        problems.append("BREACHED_PASSWORDS_FILE does not name a readable file")
    if config.medibytes_env == "test" and not under_pytest:
        problems.append("MEDIBYTES_ENV=test is for the automated tests only: it lets X-User-Id name the acting user")
    if config.medibytes_env == "production":
        for name, value in (("SESSION_SECRET", config.session_secret), ("SYSTEM_LINK_SECRET", config.system_link_secret)):
            if len(value) < MIN_SECRET_LENGTH:
                problems.append(f"{name} must be set, at least {MIN_SECRET_LENGTH} characters, when MEDIBYTES_ENV=production")
        if config.database_url.startswith("sqlite") and not config.demo_sqlite_ok:
            problems.append(
                "MEDIBYTES_ENV=production does not run on SQLite: it has none of the database protections. "
                "Use PostgreSQL, or set DEMO_SQLITE_OK=1 for a synthetic-data demo that holds no real patients"
            )
        if config.session_secret and config.session_secret == config.system_link_secret:
            problems.append("SESSION_SECRET and SYSTEM_LINK_SECRET must be different values")
        if config.database_url.startswith("postgresql") and not config.clinical_pg_schema:
            # Without the clinical schema no tenant is set and the login checks never run: no row-level security
            # (authorization AZ-14). No override, by decision: a PostgreSQL demo uses the clinical schema too.
            problems.append(
                "MEDIBYTES_ENV=production on PostgreSQL needs CLINICAL_PG_SCHEMA=1: without it there is no "
                "row-level security, no tenant isolation and no database login checks"
            )
        if config.database_url.startswith("postgresql+psycopg://") and config.clinical_pg_schema:
            if not config.migration_database_url:
                problems.append(
                    "MIGRATION_DATABASE_URL must be set when MEDIBYTES_ENV=production on PostgreSQL: "
                    "DATABASE_URL is the application login, which must not own the tables"
                )
            elif config.migration_database_url == config.database_url:
                problems.append("MIGRATION_DATABASE_URL and DATABASE_URL must be different logins")
        if config.local_demo_login:
            problems.append("LOCAL_DEMO_LOGIN must be off in production: it signs in without a password")
        problems.extend(password_list_problems(config))
    problems += [p for p in production_security_problems(config, hospital_today()) if p not in problems]
    return problems


def password_list_problems(config: Settings) -> list[str]:
    """Production: new passwords must be screened against an approved common and breached password list, refused on a
    match (ASVS 6.2.4, 6.2.12). The list is supplied by the operator from an approved, licensed source; none ships."""
    if config.medibytes_env != "production":
        return []
    problems = []
    if config.breached_passwords_mode != "enforce":
        problems.append("BREACHED_PASSWORDS_MODE must be enforce in production: a common or breached password is refused")
    if not config.breached_passwords_file:
        problems.append("BREACHED_PASSWORDS_FILE must name the approved password list in production "
                        "(build it with python -m app.build_password_list)")
    else:
        from .services.breached_passwords import list_problem

        if (problem := list_problem(config.breached_passwords_file)) and problem not in problems:
            problems.append(problem)
    return problems


def operator_refusal(config: Settings) -> str | None:
    """Why an operator command that changes a credential must not run in production, or None: the sign-in security
    settings and the password list (password_list_problems), so a password set here is screened as in the app. Checked
    before the database is opened, so a refused command changes nothing."""
    problems = production_security_problems(config, hospital_today())
    problems += [p for p in password_list_problems(config) if p not in problems]
    return "Refusing in production: " + "; ".join(problems) + "; nothing was changed." if problems else None


def security_notices(config: Settings) -> list[str]:
    """Production sign-in settings that wait on a decision: warned at start-up, never refused, because each needs the
    technical lead or the hospital first (ASVS 6.3.3, 6.1.2, 6.5.2, 6.5.5). The password list is refused instead
    (password_list_problems)."""
    if config.medibytes_env != "production":
        return []
    from .services.identity import ROLE_LABELS

    notices = []
    # MFA off, a missing role or no deadline refuse the start (production_security_problems); log is the one stage left
    if config.mfa_mode == "log":
        notices.append(f"MFA_MODE=log until {config.mfa_log_until or '(no deadline)'}: staff without a second step can "
                       "still sign in with a password alone; MFA is enforced from the next day")
    elif missing := sorted(set(ROLE_LABELS) - config.mfa_required_roles):
        notices.append(f"MFA_REQUIRED_ROLES leaves out {', '.join(missing)}: those roles can sign in with a password alone")
    if not config.password_context_words:
        notices.append("PASSWORD_CONTEXT_WORDS is empty: only the product name and each person's own name are refused "
                       "in passwords until the hospital supplies its words (ASVS 6.1.2)")
    if config.legacy_backup_codes_accepted:
        notices.append("LEGACY_BACKUP_CODES_ACCEPTED=1: 80-bit backup codes made before the change still work (ASVS 6.5.2)")
    if config.totp_accept_previous_step:
        notices.append("TOTP_ACCEPT_PREVIOUS_STEP=1: an authenticator code is accepted for up to about 60 seconds (ASVS 6.5.5)")
    return notices
