"""AUD-06: browser security headers on every response, no inline scripts but the Print button, a safe note viewer."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from app import security_headers
from app.security_headers import PRINT_HANDLER, content_security_policy, security_headers as headers_for

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
FRONTEND = ROOT / "frontend"
REQUIRED = ["Content-Security-Policy", "X-Frame-Options", "Referrer-Policy", "Permissions-Policy", "X-Content-Type-Options"]


# --- what the server sends -------------------------------------------------------------------------

@pytest.mark.parametrize("path,status", [("/api/health", 200), ("/api/patients", 401), ("/api/no-such-route", 401)])
def test_every_response_carries_the_security_headers(client, path, status):
    saved = client.headers.pop("X-User-Id", None)  # nobody signed in: these are the refusals too
    try:
        response = client.get(path)
    finally:
        if saved:
            client.headers["X-User-Id"] = saved
    assert response.status_code == status
    for name in REQUIRED:
        assert response.headers.get(name), f"{name} missing on {path}"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "microphone=(self)" in response.headers["Permissions-Policy"]
    assert "camera=()" in response.headers["Permissions-Policy"]


def test_a_signed_in_response_carries_them_too(client):
    response = client.get("/api/meta")
    assert response.status_code == 200
    for name in REQUIRED:
        assert response.headers.get(name), name


def test_the_policy_blocks_scripts_framing_and_plugins():
    policy = {part.split()[0]: part.split()[1:] for part in content_security_policy().split("; ")}
    assert policy["default-src"] == ["'self'"]
    assert "'unsafe-inline'" not in policy["script-src"] and "'unsafe-eval'" not in policy["script-src"]
    assert not any(source == "*" or source.startswith("http") for source in policy["script-src"])
    assert policy["frame-ancestors"] == ["'none'"]
    assert policy["object-src"] == ["'none'"]
    assert policy["base-uri"] == ["'self'"]
    assert policy["connect-src"] == ["'self'"]  # the browser talks to this server only
    assert "'sha256-" in " ".join(policy["script-src"])  # only the Print handler is allowed inline


def test_transport_security_is_sent_in_production_only():
    assert "Strict-Transport-Security" not in headers_for(production=False)
    assert headers_for(production=True)["Strict-Transport-Security"].startswith("max-age=")


# --- the only inline script is the Print button ---------------------------------------------------------

def test_the_generated_pages_use_no_inline_script_but_the_print_button():
    handlers, scripts = set(), []
    for source in APP.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        handlers |= set(re.findall(r"\son[a-z]+=\"([^\"]*)\"", text))
        scripts += [source.name for _ in re.finditer(r"<script", text)]
    assert handlers == {PRINT_HANDLER}, "a new inline handler would be blocked by the policy"
    assert scripts == [], f"inline <script> in {scripts}"


def test_the_policy_allows_exactly_the_print_handler():
    assert security_headers._hash(PRINT_HANDLER) in content_security_policy()
    assert "'unsafe-hashes'" in content_security_policy()


# --- the browser pages ----------------------------------------------------------------------------------

def test_the_html_shell_has_no_inline_script():
    shell = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", shell), "an inline script would be blocked by the policy"
    assert (FRONTEND / "public" / "theme-init.js").is_file()


def test_the_note_viewer_frame_cannot_run_scripts_as_the_app():
    frames = [
        (path, flags)
        for path in (FRONTEND / "src").rglob("*.tsx")
        for flags in re.findall(r"sandbox=\"([^\"]*)\"", path.read_text(encoding="utf-8"))
    ]
    assert frames, "the note viewer frame should stay sandboxed"
    for path, flags in frames:
        assert not {"allow-scripts", "allow-same-origin"} <= set(flags.split()), f"{path.name}: {flags}"


def test_the_new_tab_cannot_reach_back_to_the_app():
    text = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"tab\.opener\s*=\s*null", text)
    assert 'window.open("/demo/claim-pack.html", "_blank", "noopener")' in text


def test_netlify_sends_the_same_policy():
    config = tomllib.loads((ROOT / "netlify.toml").read_text(encoding="utf-8"))
    values = next(block["values"] for block in config["headers"] if block["for"] == "/*")
    expected = headers_for(production=False)
    for name in REQUIRED:
        assert values[name] == expected[name], name
    assert values["Strict-Transport-Security"].startswith("max-age=")
