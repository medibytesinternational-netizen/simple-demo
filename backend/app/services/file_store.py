"""File contents: in the database (table stored_files, the default) or, when STORAGE_BACKEND says so, in encrypted
objects outside it (a private folder for development, any S3-compatible bucket); the row stays the index either way.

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

from sqlalchemy import event, select
from sqlalchemy.orm import Session, undefer

from ..config import settings
from ..db import utcnow
from ..models import Document, StoredFile
from ..repositories.base import in_this_hospital
from . import file_crypto, object_store
from .file_crypto import StorageError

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


def is_inline(key: str, size: int) -> bool:
    """Whether a file's bytes stay in the database: always, with the database backend; otherwise the small ones
    and intake metadata (rewritten and polled constantly, so a round trip to an object store would only slow it)."""
    return settings.storage_backend == "database" or size < settings.file_inline_max_bytes or key.endswith("/meta.json")


def _store():
    store = object_store.store_for(settings)
    if store is None:
        raise StorageError("This file is kept in object storage, but no object store is configured (STORAGE_BACKEND)")
    return store


def put(db: Session, key: str, data: bytes, mime: str | None = None) -> str:
    if not _valid(key):
        raise ValueError(f"unsafe file key: {key!r}")
    row = db.get(StoredFile, key)
    if row is None:
        row = StoredFile(key=key)
        db.add(row)
    previous_object = row.object_key
    row.mime = mime or mimetypes.guess_type(key)[0] or "application/octet-stream"
    row.size_bytes = len(data)
    row.sha256 = hashlib.sha256(data).hexdigest()
    if is_inline(key, len(data)):
        row.content, row.storage = data, "db"
        row.object_key = row.enc_key_id = row.verified_at = None
    else:
        tenant = settings.tenant_id
        object_key = object_store.new_object_key(tenant)  # made here: nothing the client sent is ever a storage key
        blob, key_id = file_crypto.encrypt(settings, tenant, object_key, data)
        _store().put(object_key, blob)  # the object first, then the row: a failed row never points at nothing
        _track(db, new=object_key)
        row.content, row.storage = None, "object"
        row.object_key, row.enc_key_id, row.verified_at = object_key, key_id, utcnow()
    if previous_object:
        _track(db, old=previous_object)  # removed only once this transaction commits
    db.flush([row])  # sessions do not autoflush: without this a second put of the same key would insert twice
    return key


def read_object(meta: dict) -> bytes:
    """The plain bytes of an object row, checked: right hospital, decrypts (authentication tag), right size, right
    SHA-256. Any failure is a StorageError, never a partial or unchecked file."""
    object_key = meta["object_key"] or ""
    if not object_key.startswith(settings.tenant_id + "/"):
        raise StorageError("The stored file belongs to a different hospital")
    plain = file_crypto.decrypt(settings, settings.tenant_id, object_key, meta["enc_key_id"], _store().get(object_key))
    if len(plain) != meta["size_bytes"] or hashlib.sha256(plain).hexdigest() != meta["sha256"]:
        raise StorageError("The stored file failed its integrity check")
    return plain


def _row_meta(db: Session, key: str) -> dict | None:
    """One read of the file's row: where its bytes are, and the integrity record. On PostgreSQL the bytes of a
    database file arrive in the binary result format (the default text cursor sends bytea as hex, twice the size),
    on the session's own connection and transaction, so row-level security and uncommitted puts apply."""
    if db.get_bind().dialect.name == "postgresql":
        cursor = db.connection().connection.driver_connection.cursor(binary=True)
        try:
            cursor.execute(
                "SELECT storage, object_key, enc_key_id, sha256, size_bytes, content FROM stored_files WHERE tenant_id = %s AND key = %s",
                (settings.tenant_id, key),
            )
            found = cursor.fetchone()
        finally:
            cursor.close()
        if not found:
            return None
        storage, object_key, enc_key_id, sha256, size_bytes, content = found
        return {"storage": storage, "object_key": object_key, "enc_key_id": enc_key_id, "sha256": sha256,
                "size_bytes": size_bytes, "content": None if content is None else bytes(content)}
    row = db.get(StoredFile, key)
    if row is None:
        return None
    return {"storage": row.storage or "db", "object_key": row.object_key, "enc_key_id": row.enc_key_id, "sha256": row.sha256,
            "size_bytes": row.size_bytes, "content": None if row.storage == "object" else bytes(row.content)}


def get(db: Session, key: str | None) -> bytes | None:
    key = key_for(key)
    if not key:
        return None
    meta = _row_meta(db, key)
    if meta is None:
        return None
    return read_object(meta) if meta["storage"] == "object" else meta["content"]


# --- objects follow the transaction: written first, removed only when the row change is decided ----------------

def _track(db: Session, *, new: str | None = None, old: str | list[str] | None = None) -> None:
    pending = db.info.setdefault("file_objects", {"new": [], "old": []})
    if new:
        pending["new"].append(new)
    pending["old"].extend([old] if isinstance(old, str) else old or [])


def _remove(object_key: str) -> None:
    try:
        _store().delete(object_key)
    except StorageError as exc:  # never fails the request: an unreferenced encrypted object is only wasted space
        log.warning("Could not remove an unreferenced object: %s", exc)


@event.listens_for(Session, "after_commit")
def _committed(session: Session) -> None:
    pending = session.info.pop("file_objects", None)
    for object_key in (pending or {}).get("old", []):  # replaced or deleted files
        _remove(object_key)


@event.listens_for(Session, "after_transaction_end")
def _ended(session: Session, transaction) -> None:
    if transaction.parent is not None:
        return
    pending = session.info.pop("file_objects", None)  # still here: the transaction was rolled back or closed
    for object_key in (pending or {}).get("new", []):
        _remove(object_key)


def _drop(db: Session, condition) -> None:
    here = in_this_hospital(StoredFile)  # this hospital's files only, never RLS alone (authorization AZ-21)
    objects = list(db.scalars(select(StoredFile.object_key).where(condition, *here, StoredFile.object_key.isnot(None))))
    db.query(StoredFile).filter(condition, *here).delete(synchronize_session=False)
    if objects:
        _track(db, old=objects)


def delete(db: Session, *keys: str | None) -> None:
    wanted = [k for k in (key_for(k) for k in keys) if k]
    if wanted:
        _drop(db, StoredFile.key.in_(wanted))


def delete_prefix(db: Session, prefix: str) -> None:
    _drop(db, StoredFile.key.startswith(prefix, autoescape=True))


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
    for row in db.query(StoredFile).options(undefer(StoredFile.content)).filter(StoredFile.key.like("intake/%/meta.json")).all():
        meta = json.loads(bytes(row.content))
        key = key_for(meta.get("path"))
        if key and key != meta.get("path"):
            meta["path"] = key
            put(db, row.key, json.dumps(meta).encode("utf-8"), "application/json")
    db.commit()
    if imported:
        log.info("Imported %d file(s) from %s into the database", imported, root)
    return imported
