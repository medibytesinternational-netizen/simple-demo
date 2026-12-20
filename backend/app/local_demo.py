"""Local demo sign-in: one click as Admin, Senior Doctor, Junior Doctor or Nurse, with no password.

For a developer's own computer only. Nothing here trusts the browser: the server decides, on every call, whether
this is a local development setup, and the role the browser names is only a key into the fixed table below. The
session it starts is the ordinary signed session (services/auth.py), so every permission, patient-access rule and
audit entry applies exactly as after a password sign-in. Any doubt means "not available" (fail closed).
"""

from __future__ import annotations

import os
from typing import Mapping
from urllib.parse import urlsplit

from fastapi import Request

from .config import Settings, _remote_database

# key the browser may name -> (staff account, label shown, role that account must have). Fixed: no other role or account.
ROLES: dict[str, tuple[str, str, str]] = {
    "admin": ("u_meera", "Admin", "doctor"),
    "senior": ("u_arjun", "Senior Doctor", "senior_doctor"),
    "junior": ("u_kiran", "Junior Doctor", "junior_doctor"),
    "nurse": ("u_anita", "Nurse", "nurse"),
}

# Variables that hosting platforms set for the app they run. Any one of them means "not a developer's computer".
HOSTED_ENV_VARS = (
    "RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID", "RAILWAY_SERVICE_ID", "RAILWAY_PUBLIC_DOMAIN",
    "RAILWAY_STATIC_URL", "NETLIFY", "VERCEL", "RENDER", "FLY_APP_NAME", "K_SERVICE", "DYNO", "KUBERNETES_SERVICE_HOST",
)
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
# A reverse proxy adds one of these; a developer's browser reaching the backend directly or through Vite does not.
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip")


def environment_problem(config: Settings, env: Mapping[str, str] | None = None) -> str | None:
    """Why local demo sign-in is off for this configuration, or None when it is on. Reasons are for the log, not the client."""
    env = os.environ if env is None else env
    if not config.local_demo_login:
        return "LOCAL_DEMO_LOGIN is not set to 1"
    if config.medibytes_env != "development":
        return f"MEDIBYTES_ENV is {config.medibytes_env or 'unset'!r}; local demo sign-in needs it set to 'development'"
    if _remote_database(config.database_url) or _remote_database(config.migration_database_url):
        return "the database is not on this machine"
    hosted = [name for name in HOSTED_ENV_VARS if env.get(name)]
    if hosted:
        return f"this looks like a hosted deployment ({hosted[0]} is set)"
    return None


def request_problem(request: Request) -> str | None:
    """Why this particular request is not from the developer's own computer, or None."""
    if any(name in request.headers for name in PROXY_HEADERS):
        return "the request came through a proxy"
    host = urlsplit("//" + request.headers.get("host", "")).hostname
    if host not in LOOPBACK:
        return "the request was not addressed to localhost"
    if request.client is None or request.client.host not in LOOPBACK:
        return "the request did not come from this computer"
    return None


def unavailable(config: Settings, request: Request) -> str | None:
    return environment_problem(config) or request_problem(request)
