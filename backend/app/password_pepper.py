"""Seal, re-seal or unseal every stored password hash: ``python -m app.password_pepper status|seal|unseal``.

status  counts plain hashes, sealed hashes by key id, and sealed hashes no configured key opens.
seal    seals every plain hash, and re-seals those under an older key id, with the current PASSWORD_PEPPER_KEY
        (switching the pepper on, or finishing a rotation: keep the old key in PASSWORD_PEPPER_PREVIOUS_KEYS until
        this has run). Needs no password and signs nobody out.
unseal  turns every sealed hash back into plain Argon2id (the way back, while the keys exist); then unset the key.

Reversible either way while the keys exist. A hash that cannot be opened is reported and left untouched, never
overwritten. Each value is checked to open again before it is written, and everything is one transaction.
Writes an audit entry with the counts only. Never prints a key or a hash.
"""

from __future__ import annotations

import sys
from collections import Counter

from sqlalchemy import select

from .db import SessionLocal, init_db
from .models import StaffUser
from .services import password_pepper
from .services.timeline import add_audit


def _rows(db):
    return db.scalars(select(StaffUser).where(StaffUser.password_hash.is_not(None))).all()


def status(db) -> Counter:
    counts: Counter = Counter()
    for row in _rows(db):
        if not password_pepper.is_sealed(row.password_hash):
            counts["plain"] += 1
        elif password_pepper.unseal(row.id, row.password_hash) is None:
            counts["cannot_open"] += 1
        else:
            counts["sealed:" + row.password_hash[len(password_pepper.PREFIX):].partition("$")[0]] += 1
    return counts


def convert(db, action: str) -> Counter:
    """Seal (or re-seal) or unseal every hash that needs it; returns counts. Commits once."""
    counts: Counter = Counter()
    for row in _rows(db):
        plain = password_pepper.unseal(row.id, row.password_hash)
        if plain is None:
            counts["cannot_open"] += 1
            continue
        if action == "seal" and password_pepper.needs_reseal(row.password_hash):
            new = password_pepper.seal(row.id, plain)
        elif action == "unseal" and password_pepper.is_sealed(row.password_hash):
            new = plain
        else:
            counts["unchanged"] += 1
            continue
        if password_pepper.unseal(row.id, new) != plain:  # never write a value that does not open again
            raise RuntimeError("A converted hash did not open again; nothing was changed")
        row.password_hash = new
        counts["changed"] += 1
    add_audit(db, f"password_pepper_{action}", "system", "password_hashes", actor_type="system",
              actor_name="Operator command line", meta=dict(counts))
    db.commit()
    return counts


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("status", "seal", "unseal"):
        print("Usage: python -m app.password_pepper status|seal|unseal", file=sys.stderr)
        return 2
    if argv[0] == "seal" and not password_pepper.enabled():
        print("PASSWORD_PEPPER_KEY is not set; nothing was changed.", file=sys.stderr)
        return 1
    init_db()
    with SessionLocal() as db:
        counts = status(db) if argv[0] == "status" else convert(db, argv[0])
    print(", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No password hashes.")
    return 1 if counts.get("cannot_open") else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
