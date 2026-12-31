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
import os
import re

from ..config import settings
from ..errors import UserFacingError

_DIGEST_HEX = 40
MIN_ENTRIES = 3000  # ASVS 6.2.4: at least the top 3,000 passwords; a list shorter than this is refused in production
_ENTRY = re.compile(rb"[0-9A-Fa-f]{40}(:[0-9]{1,20})?\r?\n?")
_MAX_LINE = 64  # the longest valid line: 40 hex, ":", a count of up to 20 digits, CRLF (63 bytes)
_TAIL_BYTES = (MIN_ENTRIES + 1) * _MAX_LINE  # so a valid end of file always holds at least MIN_ENTRIES whole lines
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


def _order_problem(lines, where) -> str | None:
    """The first line that is not a SHA-1 digest, or not strictly after the line before it (out of order or repeated)."""
    previous = b""
    for number, line in enumerate(lines, 1):
        if len(line) > _MAX_LINE or not _ENTRY.fullmatch(line):
            return f"BREACHED_PASSWORDS_FILE {where(number)} is not a SHA-1 digest (optionally :count)"
        key = _line_key(line)
        if key <= previous:
            return f"BREACHED_PASSWORDS_FILE is not sorted or repeats an entry ({where(number)}): lookups would miss entries"
        previous = key
    return None


def list_problem(path: str) -> str | None:
    """Why this list file cannot be the production list, or None: unreadable, not in the expected format, not sorted,
    repeating an entry, or fewer than MIN_ENTRIES entries (ASVS 6.2.4, 6.2.12). Names and counts only, never a line.
    Production lists must be made with python -m app.build_password_list, which checks every line of its sources and
    writes a sorted list without repeats.
    shortcut: only the first and last MIN_ENTRIES lines are checked, so start-up stays fast on a multi-gigabyte list
    (a full scan is minutes per billion lines, in every process); a fault in between is not seen."""
    try:
        with open(path, "rb") as handle:
            head = []  # read at most _MAX_LINE + 1 bytes a line: a file without newlines is never read whole
            while len(head) < MIN_ENTRIES and (line := handle.readline(_MAX_LINE + 1)):
                head.append(line)
            if problem := _order_problem(head, lambda n: f"line {n}"):
                return problem
            if len(head) < MIN_ENTRIES:
                return f"BREACHED_PASSWORDS_FILE has {len(head)} entries; at least {MIN_ENTRIES} are needed (ASVS 6.2.4)"
            size = os.fstat(handle.fileno()).st_size
            start = max(size - _TAIL_BYTES, 0)
            handle.seek(start)
            tail = handle.readlines()  # split on "\n" only, as the lookup reads lines
            if start:
                tail = tail[1:]  # the first piece may be the end of a longer line
                if len(tail) < MIN_ENTRIES:  # valid lines are short, so the window holds MIN_ENTRIES unless one is not
                    return "BREACHED_PASSWORDS_FILE ends with a line that is not a SHA-1 digest (optionally :count)"
            return _order_problem(tail[-MIN_ENTRIES:], lambda n: f"line {n} of the last {min(len(tail), MIN_ENTRIES)}")
    except OSError:
        return "BREACHED_PASSWORDS_FILE does not name a readable file"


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
