"""AUD-04: the libraries that parse uploads and requests must not go back to vulnerable versions,
and the system-link route check must keep working on the newer FastAPI."""

from __future__ import annotations

import re
from importlib.metadata import version
from pathlib import Path

import pytest
from starlette.requests import Request

from app import main

# First versions with no known advisory (pip-audit, 2026-12-16).
MINIMUM = {"pypdf": "6.21.4", "starlette": "1.3.1", "python-multipart": "0.0.31", "python-dotenv": "1.2.2"}
REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"


def _numbers(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


@pytest.mark.parametrize("package,minimum", MINIMUM.items())
def test_installed_library_is_not_a_vulnerable_version(package, minimum):
    assert _numbers(version(package)) >= _numbers(minimum), f"{package} {version(package)} has known advisories"


@pytest.mark.parametrize("package,minimum", MINIMUM.items())
def test_requirements_pin_a_fixed_version(package, minimum):
    pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([0-9.]+)", REQUIREMENTS.read_text(), re.M))
    assert _numbers(pins[package]) >= _numbers(minimum)


def _request(method: str, path: str) -> Request:
    return Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b""})


def test_system_only_routes_are_still_found():
    # Newer FastAPI stops listing included routes in app.routes; an empty list would silently lock the
    # hospital system link out (fail closed, but broken), so this must be caught here.
    assert main._is_system_route(_request("POST", "/api/integrations/outbox/retry"))


@pytest.mark.parametrize("path", ["/api/patients", "/api/audit", "/api/health", "/api/integrations/status"])
def test_the_system_link_opens_nothing_else(path):
    assert not main._is_system_route(_request("GET", path))
