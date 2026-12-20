"""Copy database-stored files into encrypted object storage, safely and in steps (Phase 7).

    python -m app.migrate_files                 dry run (the default): counts only, nothing is written anywhere
    python -m app.migrate_files --copy          encrypt each file into the object store, read it back and check it
    python -m app.migrate_files --switch        start reading the files whose copy is verified from the object store
    python -m app.migrate_files --revert        read them from the database again (their database bytes are still there)
    python -m app.migrate_files --orphans       list encrypted objects no file row points at (read only; deletes nothing)

Add --prefix=intake/ to limit any of these to keys starting with that, and --limit=N to stop after N files.

Needs STORAGE_BACKEND=filesystem or s3 with its settings and FILE_ENCRYPTION_KEY, and runs as the application's own
login and hospital (TENANT_ID). Nothing here ever deletes or empties a database copy: --copy keeps `content`,
--switch only changes which copy is read. Removing database bytes is a separate, later, approved step.

Each file is its own short transaction, so an interrupted run is simply run again: a file already copied is skipped,
one interrupted mid-copy reuses its recorded object key (no duplicate object), a file changed meanwhile is copied afresh.
Files that stay in the database by policy (small files, intake metadata) are left alone.
A real (non-dry) run in production needs --confirm-production. The report names failed files by their storage key:
file names can be personal, so treat the report as confidential.
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid

from sqlalchemy import select

from .config import settings
from .db import SessionLocal, utcnow
from .models import StoredFile
from .services import file_crypto, file_store, object_store
from .services.file_crypto import StorageError
from .services.timeline import add_audit

MODES = ("dry-run", "copy", "switch", "revert")


def _classify(key, storage, object_key, verified_at, size, no_db_copy) -> str:
    if storage == "object":
        return "object_only" if no_db_copy else "switched"
    if file_store.is_inline(key, size):
        return "stays_in_database"
    if verified_at is not None:
        return "copied_verified"
    return "copy_in_progress" if object_key else "to_copy"


def _inventory(db) -> list[tuple[str, str, int]]:
    """(key, state, size) for every file, from the columns only: no file bytes are read."""
    rows = db.execute(select(StoredFile.key, StoredFile.storage, StoredFile.object_key, StoredFile.verified_at,
                             StoredFile.size_bytes, StoredFile.content.is_(None)).order_by(StoredFile.key))
    return [(key, _classify(key, *rest), rest[3]) for key, *rest in rows]


def _check_plain(row, data: bytes) -> None:
    if len(data) != row.size_bytes or hashlib.sha256(data).hexdigest() != row.sha256:
        raise StorageError("the database copy does not match its recorded size and SHA-256")


def _lock(db, key: str):
    return db.scalars(select(StoredFile).where(StoredFile.key == key).with_for_update()).first()  # SQLite ignores FOR UPDATE


def copy_one(key: str) -> str:
    """Encrypt one file into the object store and prove the copy. Returns "copied", "already_copied" or "changed"."""
    store = object_store.store_for(file_store.settings)
    tenant = file_store.settings.tenant_id
    with SessionLocal() as db:  # step 1: record the object key before writing, so a retry reuses it
        row = _lock(db, key)
        if row is None or row.storage != "db" or row.verified_at is not None:
            return "already_copied"
        data = bytes(row.content)
        _check_plain(row, data)
        if not row.object_key:
            row.object_key = object_store.new_object_key(tenant)
            row.enc_key_id = file_crypto.load_keys(file_store.settings)[0]
        db.commit()
        object_key, sha256 = row.object_key, row.sha256
    blob, key_id = file_crypto.encrypt(file_store.settings, tenant, object_key, data)
    store.put(object_key, blob)
    with SessionLocal() as db:  # step 2: read the copy back, check it, then mark it verified
        row = _lock(db, key)
        if row is None or row.sha256 != sha256 or row.object_key != object_key or row.storage != "db":
            return "changed"  # saved again while copying: this copy is stale, the next run starts over
        meta = {"object_key": object_key, "enc_key_id": key_id, "size_bytes": row.size_bytes, "sha256": row.sha256}
        if file_store.read_object(meta) != data:
            raise StorageError("the copy read back from the object store differs from the original")
        row.enc_key_id, row.verified_at = key_id, utcnow()
        db.commit()
    return "copied"


def switch_one(key: str) -> str:
    with SessionLocal() as db:
        row = _lock(db, key)
        if row is None or row.storage != "db" or row.verified_at is None or not row.object_key:
            return "skipped"
        data = file_store.read_object({"object_key": row.object_key, "enc_key_id": row.enc_key_id,
                                       "size_bytes": row.size_bytes, "sha256": row.sha256})  # proven again just now
        if data != bytes(row.content):
            raise StorageError("the object copy differs from the database copy")
        row.storage = "object"
        db.commit()
    return "switched"


def revert_one(key: str) -> str:
    with SessionLocal() as db:
        row = _lock(db, key)
        if row is None or row.storage != "object":
            return "skipped"
        if row.content is None:
            raise StorageError("no database copy of this file exists to read instead")
        _check_plain(row, bytes(row.content))
        row.storage = "db"
        db.commit()
    return "reverted"


def run(mode: str = "dry-run", limit: int | None = None, confirm_production: bool = False, prefix: str = "") -> dict:
    """Do one pass and return its report. A dry run writes nothing and never touches the object store.
    `prefix` limits it to keys starting with it (for example "intake/"), to move files in stages."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    cfg = file_store.settings
    if cfg.storage_backend == "database":
        raise StorageError("Set STORAGE_BACKEND to filesystem or s3 (and its settings) first")
    problems = file_crypto.config_problems(cfg)
    if problems:
        raise StorageError("; ".join(problems))
    if mode != "dry-run" and cfg.medibytes_env == "production" and not confirm_production:
        raise StorageError("Refusing to change production files without --confirm-production")
    with SessionLocal() as db:
        inventory = [item for item in _inventory(db) if item[0].startswith(prefix)]
    counts: dict[str, int] = {}
    for _, state, _ in inventory:
        counts[state] = counts.get(state, 0) + 1
    report = {"mode": mode, "tenant": cfg.tenant_id, "prefix": prefix, "backend": cfg.storage_backend, "files": len(inventory), "states": counts,
              "bytes_to_copy": sum(s for _, st, s in inventory if st in ("to_copy", "copy_in_progress")),
              "done": {}, "failed": []}
    if mode == "dry-run":
        return report
    wanted = {"copy": ("to_copy", "copy_in_progress"), "switch": ("copied_verified",), "revert": ("switched",)}[mode]
    step = {"copy": copy_one, "switch": switch_one, "revert": revert_one}[mode]
    todo = [key for key, state, _ in inventory if state in wanted][:limit]
    for key in todo:
        try:
            outcome = step(key)
            report["done"][outcome] = report["done"].get(outcome, 0) + 1
        except StorageError as exc:
            report["failed"].append({"key": key, "reason": str(exc)})
    with SessionLocal() as db:  # one audit entry per run: counts only, never file names or content
        add_audit(db, f"file_migration_{mode}", "stored_files", f"mig_{uuid.uuid4().hex[:12]}", None, actor_type="system",
                  actor_name="file migration utility", after={"done": report["done"], "failed": len(report["failed"])})
        db.commit()
    return report


def orphans() -> dict:
    """Objects of this hospital in the store that no file row points at. Read only, nothing is deleted (AUD-23).

    A failed or interrupted write can leave an encrypted object behind: wasted space, never exposed. An object
    written a moment ago whose row is not committed yet also shows here, so run this when the app is quiet and
    delete only what is still listed on a second run. The listed keys are random ids, not file names."""
    cfg = file_store.settings
    store = object_store.store_for(cfg)
    if store is None:
        raise StorageError("Set STORAGE_BACKEND to filesystem or s3 (and its settings) first")
    with SessionLocal() as db:
        known = set(db.scalars(select(StoredFile.object_key).where(StoredFile.object_key.isnot(None))))
    stored = [key for key in store.keys() if key.startswith(cfg.tenant_id + "/")]
    lost = [key for key in stored if key not in known]
    missing = sorted(known - set(stored))
    return {"tenant": cfg.tenant_id, "objects_in_store": len(stored), "orphans": lost, "rows_with_no_object": missing}


def main(argv: list[str]) -> int:
    flags = set(argv)
    if "--orphans" in flags:
        try:
            report = orphans()
        except StorageError as exc:
            print(f"{exc}. Nothing was changed.", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2))
        return 1 if report["rows_with_no_object"] else 0
    mode = "dry-run"
    for name in ("copy", "switch", "revert"):
        if f"--{name}" in flags:
            if mode != "dry-run":
                print("Choose one of --copy, --switch, --revert.", file=sys.stderr)
                return 2
            mode = name
    limit = next((int(a.split("=", 1)[1]) for a in argv if a.startswith("--limit=")), None)
    prefix = next((a.split("=", 1)[1] for a in argv if a.startswith("--prefix=")), "")
    try:
        report = run(mode, limit=limit, confirm_production="--confirm-production" in flags, prefix=prefix)
    except (StorageError, ValueError) as exc:
        print(f"{exc}. Nothing was changed.", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
