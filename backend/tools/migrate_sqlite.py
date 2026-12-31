"""Copy a read-only SQLite snapshot into an empty PostgreSQL clinical schema.

Run after ``alembic upgrade head`` and before starting the app:

    python tools/migrate_sqlite.py /path/to/medibytes-copy.db \
        --database-url "$DATABASE_URL" --uploads-dir /path/to/uploads \
        --report migration-report.json

The SQLite source is opened read-only. A non-empty PostgreSQL target is refused. All rows,
reference data, derived facts and intake metadata load in one PostgreSQL transaction.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import psycopg
from psycopg import sql
from sqlalchemy import Boolean, JSON, create_engine
from sqlalchemy.dialects.postgresql import ARRAY


BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_TOOLS = BACKEND_DIR.parent / "docs" / "postgresql" / "clinical-db" / "tools"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(PROJECT_TOOLS))


def safe_relative_path(path: str | None, uploads_dir: Path) -> str | None:
    """Normalize an upload path and reject absolute or traversal paths outside storage."""
    if not path:
        return None
    raw = str(path).replace("\\", "/")
    root = uploads_dir.resolve()
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            relative = candidate.resolve(strict=False).relative_to(root)
        except ValueError:
            if "/uploads/" not in raw:
                raise ValueError(f"absolute file path is outside uploads: {path}") from None
            relative = PurePosixPath(raw.split("/uploads/", 1)[1])
    else:
        relative = PurePosixPath(raw)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError(f"unsafe relative file path: {path}")
    resolved = (root / Path(*relative.parts)).resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError(f"file path escapes uploads: {path}") from None
    return PurePosixPath(*relative.parts).as_posix()


def file_digest(relative_path: str | None, uploads_dir: Path) -> dict:
    if not relative_path:
        return {"path": None, "exists": False, "sha256": None, "size_bytes": None}
    path = (uploads_dir / relative_path).resolve(strict=False)
    root = uploads_dir.resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise ValueError(f"file path escapes uploads: {relative_path}") from None
    if not path.is_file():
        return {"path": relative_path, "exists": False, "sha256": None, "size_bytes": None}
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": relative_path, "exists": True, "sha256": digest.hexdigest(), "size_bytes": path.stat().st_size}


def _parse_source_value(value, column) -> object:
    if value is None:
        return None
    if isinstance(column.type, (JSON, ARRAY)) and isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(column.type, Boolean):
        return bool(value)
    return value


def read_sqlite_snapshot(source: Path) -> dict[str, list[dict]]:
    """Read only known app tables, decoding the JSON columns using their ORM declarations."""
    os.environ["DATABASE_URL"] = "sqlite:///:memory:"
    os.environ["CLINICAL_PG_SCHEMA"] = "0"
    from app import models, models_ext  # noqa: F401
    from app.db import Base

    uri = f"file:{quote(str(source.resolve()), safe='/')}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        available = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        world: dict[str, list[dict]] = {}
        for table in Base.metadata.sorted_tables:
            if table.name not in available:
                world[table.name] = []
                continue
            actual_columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table.name}")')}
            columns = [column for column in table.columns if column.name in actual_columns]
            names = ", ".join(f'"{column.name}"' for column in columns)
            rows = connection.execute(f'SELECT {names} FROM "{table.name}"').fetchall()
            world[table.name] = [
                {column.name: _parse_source_value(row[column.name], column) for column in columns}
                for row in rows
            ]
        return world
    finally:
        connection.close()


def _orphan_report(world: dict[str, list[dict]]) -> list[dict]:
    patients = {row.get("id") for row in world.get("patients", [])}
    encounters = {row.get("id") for row in world.get("encounters", [])}
    events = {row.get("id") for row in world.get("timeline_events", [])}
    orphans = []
    for table, rows in world.items():
        if table == "users":
            continue
        for index, row in enumerate(rows):
            if not row:
                continue
            identity = row.get("id") or row.get("audio_id") or row.get("code") or index
            for field, known in (("patient_id", patients), ("encounter_id", encounters),
                                 ("source_event_id", events), ("transcript_event_id", events),
                                 ("supersedes_event_id", events)):
                ref = row.get(field)
                if ref and not str(ref).startswith("intake:") and ref not in known:
                    orphans.append({"table": table, "row_id": str(identity), "field": field, "missing_id": str(ref)})
    return orphans


def _event_chain_report(events: list[dict]) -> dict:
    by_id = {event.get("id"): event for event in events if event and event.get("id")}
    successors: dict[str, str] = {}
    problems = []
    for event in by_id.values():
        previous = event.get("supersedes_event_id")
        if not previous:
            continue
        if previous not in by_id:
            problems.append({"event_id": event["id"], "issue": "missing predecessor", "predecessor_id": previous})
            continue
        if by_id[previous].get("patient_id") != event.get("patient_id"):
            problems.append({"event_id": event["id"], "issue": "predecessor belongs to another patient", "predecessor_id": previous})
        if previous in successors:
            problems.append({"event_id": event["id"], "issue": "predecessor has multiple successors", "predecessor_id": previous})
        successors[previous] = event["id"]
    for start in by_id:
        seen = set()
        current = start
        while current in by_id and by_id[current].get("supersedes_event_id"):
            if current in seen:
                problems.append({"event_id": start, "issue": "supersede cycle"})
                break
            seen.add(current)
            current = by_id[current]["supersedes_event_id"]
    return {"events": len(by_id), "superseded_events": len(successors), "problems": problems,
            "created_xact": "assigned by the PostgreSQL insert trigger during the load transaction"}


def _load_intake_meta(world: dict[str, list[dict]], uploads_dir: Path, file_info) -> None:
    """Intake captures from their meta.json: a stored_files row, or (older data) a file on disk."""
    found: dict[str, tuple[str, dict, str | None]] = {}
    for row in world.get("stored_files", []):
        if re.fullmatch(r"intake/[^/]+/meta\.json", row["key"]):
            try:
                found[row["key"]] = (row["key"], json.loads(bytes(row["content"])), row.get("created_at"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"cannot read intake metadata {row['key']}: {exc}") from exc
    intake_dir = uploads_dir / "intake"
    for meta_path in sorted(intake_dir.glob("itk_*/meta.json")) if intake_dir.exists() else []:
        key = meta_path.relative_to(uploads_dir).as_posix()
        if key in found:
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read intake metadata {meta_path}: {exc}") from exc
        try:
            created_at = datetime.fromtimestamp(meta_path.stat().st_mtime).isoformat(timespec="seconds")
        except OSError:
            created_at = None
        found[key] = (key, meta, created_at)
    captures = []
    for key, meta, created_at in (found[k] for k in sorted(found)):
        capture_id = str(meta.get("id") or key.split("/")[1])
        if not re.fullmatch(r"itk_[0-9a-f]{12}", capture_id):
            raise ValueError(f"invalid intake id in {key}: {capture_id}")
        relative = safe_relative_path(meta.get("path"), uploads_dir)
        file_info(relative)
        consent_at = meta.get("consent_at")
        if meta.get("kind") == "audio" and not (meta.get("consent_by") and consent_at):
            raise ValueError(f"audio intake {capture_id} has no recorded consent; refusing to guess")
        captures.append({
            "id": capture_id, "kind": meta.get("kind"), "filename": meta.get("filename"), "mime": meta.get("mime"),
            "path": relative, "doc_type": meta.get("doc_type"), "status": meta.get("status") or "pending",
            "fields": meta.get("fields") or {}, "method": meta.get("method"), "error": meta.get("error"),
            "audio_id": meta.get("audio_id"), "consent_by": meta.get("consent_by"), "consent_at": consent_at,
            "patient_id": meta.get("attached_to"), "created_at": created_at,
        })
    world["intake_captures"] = captures


def _normalize_paths(world: dict[str, list[dict]], uploads_dir: Path) -> list[dict]:
    """Relative keys for every stored path, with a digest per file. File contents come from the source's
    stored_files table; a file still found only on disk is added to it, so the target holds every file."""
    file_report = []
    if any(row.get("storage") == "object" for row in world.get("stored_files", [])):
        raise ValueError("Files kept in encrypted object storage cannot be moved by this tool: it copies database-stored files only")
    stored = {row["key"]: row for row in world.setdefault("stored_files", [])}

    def file_info(relative: str | None) -> dict:
        if relative in stored:
            data = bytes(stored[relative]["content"])
            info = {"path": relative, "exists": True, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        else:
            info = file_digest(relative, uploads_dir)
            if info["exists"]:
                data = (uploads_dir / relative).read_bytes()
                stored[relative] = {"key": relative, "mime": None, "content": data, "size_bytes": len(data),
                                    "sha256": info["sha256"], "created_at": None}
                world["stored_files"].append(stored[relative])
        file_report.append(info)
        return info

    for row in world.get("documents", []):
        relative = safe_relative_path(row.get("path"), uploads_dir)
        row["path"] = relative
        info = file_info(relative)
        row["file_sha256"] = info["sha256"]
        row["file_size_bytes"] = info["size_bytes"]
    _load_intake_meta(world, uploads_dir, file_info)
    return file_report


def _reconciliation(world: dict[str, list[dict]], files: list[dict]) -> dict:
    row_counts = {table: len(rows) for table, rows in sorted(world.items()) if table != "timeline_events"}
    row_counts["timeline_events"] = len(world.get("timeline_events", []))
    money = {}
    for table, columns in {"bill_line_items": ("amount", "expected_amount"), "tariff_items": ("unit_price",)}.items():
        for column in columns:
            total = sum(float(row.get(column) or 0) for row in world.get(table, []))
            money[f"{table}.{column}"] = round(total, 2)
    event_chains = _event_chain_report(world.get("timeline_events", []))
    return {"row_counts": row_counts, "money_sums": money, "files": files, "event_chain": event_chains}


def _require_empty_target(database_url: str) -> None:
    conninfo = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(conninfo) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT version_num FROM alembic_version")
            version = cursor.fetchone()
            if not version or version[0] != "0024_notice_after_failures":
                raise RuntimeError("target must be at Alembic revision 0024_notice_after_failures before importing")
            # Row-level security (FORCE, so the table owner too) hides every other hospital's rows, tenants
            # included, from the counts below, which would then all read 0. Only a login that bypasses it can check.
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if not cursor.fetchone()[0]:
                raise RuntimeError("the import must run as a superuser or BYPASSRLS login: row-level security would hide "
                                   "other hospitals' rows from the check that the target is empty")
            cursor.execute("SELECT id FROM tenants ORDER BY id LIMIT 5")
            existing = [row[0] for row in cursor.fetchall()]
            if existing:
                raise RuntimeError(f"target already holds tenant(s) {', '.join(existing)}; refusing to import into a used database")
            cursor.execute("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                  AND table_name <> 'alembic_version'
            """)
            for (table_name,) in cursor.fetchall():
                cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table_name)))
                count = cursor.fetchone()[0]
                if count and table_name not in {"concepts", "concept_aliases", "concept_relations", "contradiction_rules"}:
                    raise RuntimeError(f"target table {table_name} is not empty; refusing to import or duplicate data")


def migrate(source: Path, database_url: str, uploads_dir: Path, tenant: str, report_path: Path,
            fail_after: int | None = None, dry_run: bool = False) -> dict:
    if not source.is_file():
        raise FileNotFoundError(source)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", tenant):
        raise ValueError("tenant id must match [a-z][a-z0-9_]{0,31}")
    if not database_url.startswith("postgresql+psycopg://"):
        raise ValueError("target must use postgresql+psycopg://")
    if not dry_run:
        _require_empty_target(database_url)

    world = read_sqlite_snapshot(source.resolve())
    files = _normalize_paths(world, uploads_dir.resolve())
    # After _normalize_paths, which loads intake_captures (patient_id from meta.json attached_to): those
    # rows must be checked too, or a missing patient only shows up as an unexplained FK error at COMMIT.
    orphans = _orphan_report(world)
    reconciliation = _reconciliation(world, files)
    reconciliation["orphans"] = orphans
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if orphans:
        report_path.write_text(json.dumps(reconciliation, indent=2), encoding="utf-8")
        raise RuntimeError(f"found {len(orphans)} orphan references; report written to {report_path}")
    if reconciliation["event_chain"]["problems"]:
        report_path.write_text(json.dumps(reconciliation, indent=2), encoding="utf-8")
        raise RuntimeError("event supersede chain validation failed; see reconciliation report")

    project = __import__("project")
    world["events"] = world.pop("timeline_events", [])
    stats: dict = {}
    statements = [*project.reference_data(), *project.project_world(world, tenant, stats)]
    reconciliation["projection"] = stats
    reconciliation["tenant_id"] = tenant
    reconciliation["source"] = str(source.resolve())
    reconciliation["target"] = database_url.split("@")[-1]
    reconciliation["dry_run"] = dry_run
    if dry_run:
        report_path.write_text(json.dumps(reconciliation, indent=2), encoding="utf-8")
        return reconciliation

    conninfo = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    executed = 0
    try:
        with psycopg.connect(conninfo) as connection:
            with connection.cursor() as cursor:
                for statement in statements:
                    if statement.strip():
                        cursor.execute(statement)
                        executed += 1
                        if fail_after is not None and executed >= fail_after:
                            raise RuntimeError(f"fault injection after {executed} statements")
    except Exception:
        raise
    report_path.write_text(json.dumps(reconciliation, indent=2), encoding="utf-8")
    return reconciliation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite_copy", type=Path, help="read-only SQLite file to migrate")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL"), help="empty PostgreSQL target URL")
    parser.add_argument("--uploads-dir", type=Path, default=BACKEND_DIR / "uploads")
    parser.add_argument("--tenant-id", default="demo_hospital")
    parser.add_argument("--report", type=Path, default=Path("migration-report.json"))
    parser.add_argument("--fail-after", type=int, help="test-only rollback injection after N SQL statements")
    parser.add_argument("--dry-run", action="store_true", help="validate and report without writing to PostgreSQL")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")
    result = migrate(args.sqlite_copy, args.database_url, args.uploads_dir, args.tenant_id,
                     args.report, fail_after=args.fail_after, dry_run=args.dry_run)
    print(json.dumps({"tenant_id": result["tenant_id"], "row_counts": result["row_counts"],
                      "file_count": len(result["files"]), "report": str(args.report)}, indent=2))


if __name__ == "__main__":
    main()
