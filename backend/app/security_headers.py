"""Browser security headers, sent on every response (AUD-06). netlify.toml carries the same values;
a test keeps the two equal."""

from __future__ import annotations

import base64
import hashlib

# The only inline script the app makes: the Print button on the note and form pages it generates.
# The policy allows that exact handler by its hash, so no other inline script can run.
PRINT_HANDLER = "window.print()"

# On every /api/ response (main.security_headers_middleware): API answers may hold patient data.
API_CACHE_CONTROL = "no-store"


def _hash(source: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(source.encode()).digest()).decode() + "'"


def content_security_policy() -> str:
    return "; ".join([
        "default-src 'self'",
        f"script-src 'self' 'unsafe-hashes' {_hash(PRINT_HANDLER)}",
        # style="" attributes need unsafe-inline; Inter is loaded from Google Fonts.
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data: blob:",
        "media-src 'self' blob:",
        "connect-src 'self'",
        "frame-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


def security_headers(production: bool) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": content_security_policy(),
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        # The app records the microphone and nothing else.
        "Permissions-Policy": "microphone=(self), camera=(), geolocation=(), payment=(), usb=()",
    }
    if production:  # only where the app is served over HTTPS
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return headers
