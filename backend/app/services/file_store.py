"""File contents kept in the database (table stored_files) instead of on disk under UPLOADS_DIR.

A file is addressed by its key: the relative path it used to have under UPLOADS_DIR, such as
``notes/evt_x.html`` or ``intake/itk_x/meta.json``. Document.path and intake metadata store that key.
Writes join the caller's transaction, so a file is saved or rolled back with the row that points at it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Document, StoredFile

log = logging.getLogger("medibytes.file_store")

# The same shape the clinical schema's CHECK constraints accept for a relative path.
KEY_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*")


def _valid(key: str) -> bool:
    return bool(KEY_RE.fullmatch(key)) and not any(set(part) == {"."} for part in key.split("/"))


def key_for(path: str | None) -> str | None:
    """The key for a stored path: unchanged if already a key, else made relative to UPLOADS_DIR
    (paths written before files moved into the database were absolute)."""
    if not path:
        return None
    raw = str(path).replace("\\", "/")
    for root in (settings.uploads_dir.resolve().as_posix(), settings.uploads_dir.as_posix()):
        if raw.startswith(root.rstrip("/") + "/"):
            return raw[len(root.rstrip("/")) + 1:]
    if "/uploads/" in raw:
        return raw.split("/uploads/", 1)[1]
    return raw.lstrip("/")


def put(db: Session, key: str, data: bytes, mime: str | None = None) -> str:
    if not _valid(key):
        raise ValueError(f"unsafe file key: {key!r}")
    row = db.get(StoredFile, key)
    if row is None:
        row = StoredFile(key=key)
        db.add(row)
    row.content = data
    row.mime = mime or mimetypes.guess_type(key)[0] or "application/octet-stream"
    row.size_bytes = len(data)
    row.sha256 = hashlib.sha256(data).hexdigest()
    db.flush([row])  # sessions do not autoflush: without this a second put of the same key would insert twice
    return key


def get(db: Session, key: str | None) -> bytes | None:
    key = key_for(key)
    row = db.get(StoredFile, key) if key else None
    return bytes(row.content) if row else None


def delete(db: Session, *keys: str | None) -> None:
    wanted = [k for k in (key_for(k) for k in keys) if k]
    if wanted:
        db.query(StoredFile).filter(StoredFile.key.in_(wanted)).delete(synchronize_session=False)


def delete_prefix(db: Session, prefix: str) -> None:
    db.query(StoredFile).filter(StoredFile.key.startswith(prefix, autoescape=True)).delete(synchronize_session=False)


def import_uploads_dir(db: Session) -> int:
    """Copy every file under UPLOADS_DIR into stored_files and point old absolute paths at keys.

    Safe to run on every start: a key already in the database is never overwritten. Returns the
    number of files copied. The folder itself is left alone; delete it once the import is confirmed.
    """
    imported = 0
    root = settings.uploads_dir
    if root.is_dir():
        root = root.resolve()
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            key = path.relative_to(root).as_posix()
            if not _valid(key):
                log.warning("Not importing %s: its name is not a safe storage key", key)
                continue
            data = path.read_bytes()
            existing = db.get(StoredFile, key)
            if existing is not None:
                if existing.sha256 != hashlib.sha256(data).hexdigest():
                    log.warning("Not importing %s: the database already holds different content for it", key)
                continue
            put(db, key, data)
            imported += 1
    for document in db.query(Document).filter(Document.path.isnot(None), Document.path != ""):
        key = key_for(document.path)
        if key != document.path:
            document.path = key
    for row in db.query(StoredFile).filter(StoredFile.key.like("intake/%/meta.json")).all():
        meta = json.loads(bytes(row.content))
        key = key_for(meta.get("path"))
        if key and key != meta.get("path"):
            meta["path"] = key
            put(db, row.key, json.dumps(meta).encode("utf-8"), "application/json")
    db.commit()
    if imported:
        log.info("Imported %d file(s) from %s into the database", imported, root)
    return imported
