"""Build the BREACHED_PASSWORDS_FILE from lists the hospital has approved (ASVS 6.2.4, 6.2.12), offline:

    python -m app.build_password_list OUT [--plain common.txt]... [--sha1 pwned-passwords-sorted.txt]...

--plain: one password per line (a common-password list). Each is normalised the way a new password is (NFKC) and
kept only if the password policy would otherwise accept its length, since a shorter one is refused anyway; ASVS
6.2.4 asks for the top passwords that match the policy. --sha1: a file already in the Have I Been Pwned format
(upper-case SHA-1, optional ":count", sorted by hash). Everything is merged into one sorted, de-duplicated file of
SHA-1 lines that services/breached_passwords.py binary-searches. The --sha1 files are streamed, never loaded, so the
full download works with little memory. No password is printed; nothing is sent anywhere.
"""

from __future__ import annotations

import hashlib
import heapq
import sys
from collections.abc import Iterable, Iterator

from .services.auth import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, normalise_password


def plain_digests(lines: Iterable[str]) -> list[str]:
    """Sorted SHA-1 digests of the passwords that meet the length policy (NFKC first, as in check_password_policy)."""
    keep = set()
    for line in lines:
        password = normalise_password(line.rstrip("\r\n"))
        if MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            keep.add(hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper())
    return sorted(keep)


def sha1_digests(lines: Iterable[str]) -> Iterator[str]:
    """Digests from a sorted HIBP-format file; refuses one that is not sorted or not SHA-1 (the lookup needs both)."""
    previous = ""
    for number, line in enumerate(lines, 1):
        digest = line[:40].upper()
        if not line.strip():
            continue
        if len(digest) != 40 or any(c not in "0123456789ABCDEF" for c in digest):
            raise ValueError(f"line {number} is not a SHA-1 hex digest")
        if digest < previous:
            raise ValueError(f"line {number} is out of order: the file must be sorted by hash")
        previous = digest
        yield digest


def merge(sources: list[Iterable[str]]) -> Iterator[str]:
    last = None
    for digest in heapq.merge(*sources):
        if digest != last:
            yield digest
            last = digest


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("--") or len(argv) % 2 == 0:
        print("Usage: python -m app.build_password_list OUT [--plain FILE]... [--sha1 FILE]...", file=sys.stderr)
        return 2
    out, pairs = argv[0], list(zip(argv[1::2], argv[2::2]))
    if not pairs or any(flag not in ("--plain", "--sha1") for flag, _ in pairs):
        print("Give at least one --plain or --sha1 file.", file=sys.stderr)
        return 2
    handles, sources = [], []
    try:
        for flag, path in pairs:
            handle = open(path, encoding="utf-8-sig", errors="replace")  # -sig: a leading BOM is not part of the first line
            handles.append(handle)
            sources.append(plain_digests(handle) if flag == "--plain" else sha1_digests(handle))
        written = 0
        with open(out, "w", encoding="ascii", newline="\n") as target:
            for digest in merge(sources):
                target.write(digest + "\n")
                written += 1
    except (OSError, ValueError) as exc:
        print(f"{exc}; {out} is incomplete, do not use it.", file=sys.stderr)
        return 1
    finally:
        for handle in handles:
            handle.close()
    print(f"Wrote {written} hashes to {out}. Set BREACHED_PASSWORDS_FILE={out} and, once approved, BREACHED_PASSWORDS_MODE=enforce.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
