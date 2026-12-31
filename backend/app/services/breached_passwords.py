"""Known-breached password screening, offline only (NIST SP 800-63B-4: compare new passwords with a breach list).

The list is a file the operator supplies (BREACHED_PASSWORDS_FILE): one upper-case SHA-1 hex digest per line, sorted,
optionally followed by ":count" (the format of the Have I Been Pwned "Pwned Passwords" download, ordered by hash).
A lookup is a binary search on the file, so a list of any size needs no memory and no start-up time. Nothing is
sent anywhere: the HIBP range API would be an outbound call, which needs the hospital's approval first.

BREACHED_PASSWORDS_MODE: off (no check), log (a match is accepted and a security event written), enforce (a match
is refused). Applied in auth.check_password_policy, so every way a password is set is screened the same way:
the operator command line, a self-service change and an Admin-issued reset code.
"""

from __future__ import annotations

import hashlib
import logging

from ..config import settings
from ..errors import UserFacingError

_DIGEST_HEX = 40
UNAVAILABLE_MESSAGE = ("New passwords cannot be checked against the breached-password list right now, so none can be "
                       "set. Ask an Admin to check the server's BREACHED_PASSWORDS_FILE")


def _line_key(line: bytes) -> bytes:
    return line[:_DIGEST_HEX].upper()


def _first_line_from(handle, position: int) -> bytes:
    """The first whole line starting at or after ``position``."""
    if position == 0:
        handle.seek(0)
    else:
        handle.seek(position - 1)
        handle.readline()  # finishes the line ``position`` falls in; if position starts a line, consumes only "\n"
    return handle.readline()


def in_list(path: str, password: str) -> bool:
    """Whether the password's SHA-1 is in the sorted list file."""
    # SHA-1 is the list's own format: this looks a password up, it does not protect one.
    target = hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper().encode()
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        low, high = 0, handle.tell()
        while low < high:  # the smallest position whose next whole line is >= target
            middle = (low + high) // 2
            line = _first_line_from(handle, middle)
            if not line or _line_key(line) >= target:
                high = middle
            else:
                low = middle + 1
        return _line_key(_first_line_from(handle, low)) == target


def is_breached(password: str) -> bool:
    """True when screening is on, a list is configured and the password is in it. A configured list that cannot be
    read fails closed in enforce mode (UserFacingError: nothing is set, and a reset code is not spent) and is only
    reported in log mode. Start-up already refuses a list file that is missing."""
    if settings.breached_passwords_mode == "off" or not settings.breached_passwords_file:
        return False
    try:
        return in_list(settings.breached_passwords_file, password)
    except OSError:
        logging.getLogger("medibytes.auth").error("BREACHED_PASSWORDS_FILE could not be read; the password was not screened")
        if settings.breached_passwords_mode == "enforce":
            raise UserFacingError(UNAVAILABLE_MESSAGE) from None
        return False
