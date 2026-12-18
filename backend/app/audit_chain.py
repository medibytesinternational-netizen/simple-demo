"""Tamper evidence for the audit trail (Phase 5).

Every audit entry written from now on joins a per-hospital SHA-256 hash chain: it gets the next `seq`
(1, 2, ...), the previous entry's hash as `prev_hash`, and `row_hash` over its own contents. Editing,
deleting or reordering an entry breaks the chain from that point, and `verify_chain` says where.

Entries written before the chain existed keep NULL here: they are *legacy, unchained* history. They are not
rewritten. The first chained entry's `prev_hash` is a digest of all of them (the baseline), so changing the
legacy history later is detected too.

What it cannot do alone: the chain proves the stored entries are consistent with each other, not that the
newest ones are still there (a deleted tail leaves a valid, shorter chain) and not that the whole database
was not replaced. A signed checkpoint (`make_checkpoint`), kept outside this server, closes that gap.

The append-only triggers (migration 0011, and db.py for SQLite) and the app login's privileges are what stop
a change in the first place; this module is how a change that got past them is found.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone

from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from .errors import UserFacingError
from .config import MIN_SECRET_LENGTH, settings
from .dates import HOSPITAL_TIMEZONE
from .db import utcnow
from .models import AuditEntry

BASELINE_LABEL = b"medibytes-audit-baseline-v1"
MAX_PROBLEMS = 20


# ------------------------------------------------------------------------------------------ hashing
def _scope() -> list:
    """Restrict to this hospital. Row-level security does it for the restricted login; a superuser login does not."""
    return [AuditEntry.tenant_id == settings.tenant_id] if hasattr(AuditEntry, "tenant_id") else []


def _json(value) -> object:
    return json.loads(json.dumps(value if value is not None else {}))  # the form the database hands back


def canonical(entry: AuditEntry, seq: int | None, prev_hash: bytes | None) -> bytes:
    created = entry.created_at
    if created is not None and created.tzinfo is not None:
        created = created.astimezone(HOSPITAL_TIMEZONE).replace(tzinfo=None)
    body = {
        "hospital": getattr(entry, "tenant_id", None) or "",
        "seq": seq, "prev": prev_hash.hex() if prev_hash else None,
        "id": entry.id, "actor_type": entry.actor_type, "actor_name": entry.actor_name,
        "action": entry.action, "entity_type": entry.entity_type, "entity_id": entry.entity_id,
        "patient_id": entry.patient_id,
        "before": _json(entry.before), "after": _json(entry.after), "meta": _json(entry.meta),
        "created_at": created.isoformat(timespec="microseconds") if created else None,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def row_hash(entry: AuditEntry, seq: int, prev_hash: bytes) -> bytes:
    return hashlib.sha256(canonical(entry, seq, prev_hash)).digest()


def legacy_digest(db: Session) -> tuple[bytes, int]:
    """SHA-256 over every unchained entry, oldest first, and how many there are."""
    digest, count = hashlib.sha256(BASELINE_LABEL), 0
    stmt = (select(AuditEntry).where(*_scope(), AuditEntry.seq.is_(None))
            .order_by(AuditEntry.created_at, AuditEntry.id).execution_options(yield_per=500))
    for entry in db.scalars(stmt):
        digest.update(canonical(entry, None, None) + b"\n")
        count += 1
    return digest.digest(), count


# ----------------------------------------------------------------------------------------- writing
def _lock_chain(session: Session) -> None:
    """Take turns with every other writer of this hospital's chain, until this transaction ends."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"audit:{settings.tenant_id}"})
    else:
        # A write takes SQLite's database-wide write lock now (others wait), so the head read below is the
        # head this transaction will extend. The table is a one-column mutex; it is created here, not only
        # by db.init_db, because a scratch database built with create_all has no init_db.
        session.execute(text("CREATE TABLE IF NOT EXISTS audit_chain_lock (n INTEGER)"))
        session.execute(text("UPDATE audit_chain_lock SET n = n + 1"))


@event.listens_for(Session, "before_flush")
def _chain_new_entries(session: Session, flush_context, instances) -> None:
    pending = [obj for obj in session.new if isinstance(obj, AuditEntry) and obj.seq is None]
    if not pending:
        return
    for entry in pending:
        entry.created_at = entry.created_at or utcnow()
    pending.sort(key=lambda entry: (entry.created_at, entry.id))
    _lock_chain(session)
    head = session.execute(
        select(AuditEntry.seq, AuditEntry.row_hash).where(*_scope(), AuditEntry.seq.is_not(None))
        .order_by(AuditEntry.seq.desc()).limit(1)
    ).first()
    seq, prev = (head[0], bytes(head[1])) if head else (0, legacy_digest(session)[0])
    # Entries numbered by an earlier flush that has not inserted them yet (a flush of chosen objects only)
    # are part of the chain too: carry on after the highest of them.
    waiting = [obj for obj in session.new if isinstance(obj, AuditEntry) and obj.seq is not None and obj.seq > seq]
    if waiting:
        last = max(waiting, key=lambda entry: entry.seq)
        seq, prev = last.seq, bytes(last.row_hash)
    for entry in pending:
        seq += 1
        entry.seq, entry.prev_hash = seq, prev
        entry.row_hash = prev = row_hash(entry, seq, prev)


# -------------------------------------------------------------------------------------- verifying
def _environment(db: Session) -> str | None:
    if db.get_bind().dialect.name == "postgresql":
        if not settings.clinical_pg_schema:
            return None  # the plain test schema has no tenants table and no triggers
        return db.execute(text("SELECT environment FROM tenants WHERE id = :id"), {"id": settings.tenant_id}).scalar()
    return db.execute(text("SELECT environment FROM audit_guard LIMIT 1")).scalar()


def _protected(db: Session) -> bool:
    """Whether the append-only triggers are in the database and switched on."""
    if db.get_bind().dialect.name == "postgresql":
        if not settings.clinical_pg_schema:
            return False
        names = db.execute(text(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'audit_entries'::regclass AND NOT tgisinternal AND tgenabled IN ('O', 'A')"
        )).scalars().all()
        return {"trg_audit_append_only", "trg_audit_no_truncate"} <= set(names)
    names = db.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit_entries'")).scalars().all()
    return {"trg_audit_no_update", "trg_audit_delete_demo_only"} <= set(names)


def verify_chain(db: Session, *, hash_at_seq: int | None = None) -> dict:
    """Check the whole chain. Never changes anything. `ok` is True only when every chained entry is where,
    and what, its hash says and the legacy history still matches its baseline."""
    problems: list[dict] = []

    def problem(seq, code, detail):
        if len(problems) < MAX_PROBLEMS:
            problems.append({"seq": seq, "code": code, "detail": detail})

    baseline, legacy = legacy_digest(db)
    expected_seq, prev, count, at_seq_hash, head_hash = 1, baseline, 0, None, None
    stmt = (select(AuditEntry).where(*_scope(), AuditEntry.seq.is_not(None)).order_by(AuditEntry.seq)
            .execution_options(yield_per=500))
    for entry in db.scalars(stmt):
        count += 1
        if entry.seq != expected_seq:
            problem(entry.seq, "gap", f"entries {expected_seq} to {entry.seq - 1} are missing")
        if entry.prev_hash is None or bytes(entry.prev_hash) != prev:
            code = "legacy_changed" if count == 1 else "link_broken"
            problem(entry.seq, code, "the entry before this one was removed, changed or moved"
                    if count > 1 else "the unchained history before the chain has changed")
        if entry.row_hash is None or bytes(entry.row_hash) != row_hash(entry, entry.seq, bytes(entry.prev_hash or b"")):
            problem(entry.seq, "entry_changed", "the entry does not match its hash")
        prev = bytes(entry.row_hash) if entry.row_hash else b""  # carry on from what is stored: one break, one report
        expected_seq = entry.seq + 1
        head_hash = prev
        if entry.seq == hash_at_seq:
            at_seq_hash = prev
    environment = _environment(db)
    protected = _protected(db)
    return {
        "hospital": settings.tenant_id,
        "ok": not problems,
        "first_break_seq": problems[0]["seq"] if problems else None,
        "problems": problems,
        "chained_entries": count,
        "head_seq": expected_seq - 1 if count else None,
        "head_hash": head_hash.hex() if head_hash else None,
        "legacy_entries": legacy,
        "legacy_baseline": baseline.hex(),
        "legacy_note": ("Entries written before the hash chain existed are unchained history: they are kept as they "
                        "were and protected only by the baseline digest, not entry by entry.") if legacy else None,
        "environment": environment,
        "triggers_in_place": protected,
        "enforcement": ("enforced" if environment == "production" and protected
                        else "demo_not_enforced" if environment == "demo"
                        else "not_enforced"),
        "hash_at_seq": at_seq_hash.hex() if at_seq_hash else None,
    }


# ----------------------------------------------------------------------------------- checkpoints
def _sign(payload: dict, key: str) -> str:
    return hmac.new(key.encode(), json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def _usable_key(key: str | None) -> str:
    key = key if key is not None else settings.audit_checkpoint_key
    if len(key) < MIN_SECRET_LENGTH:
        raise UserFacingError(f"AUDIT_CHECKPOINT_KEY must be set, at least {MIN_SECRET_LENGTH} characters, to sign or check a checkpoint")
    return key


def make_checkpoint(db: Session, key: str | None = None) -> dict:
    """A signed statement of where the chain stands now. Store it somewhere other than this server."""
    key = _usable_key(key)
    report = verify_chain(db)
    if not report["ok"]:
        raise UserFacingError(f"The chain does not verify (first break at entry {report['first_break_seq']}); not signing it")
    if not report["chained_entries"]:
        raise UserFacingError("No chained audit entries yet; nothing to checkpoint")
    payload = {
        "version": 1, "hospital": report["hospital"], "seq": report["head_seq"], "row_hash": report["head_hash"],
        "chained_entries": report["chained_entries"], "legacy_entries": report["legacy_entries"],
        "legacy_baseline": report["legacy_baseline"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return {**payload, "signature": _sign(payload, key)}


def verify_checkpoint(db: Session, checkpoint: dict, key: str | None = None) -> dict:
    """The chain report, plus whether this checkpoint is genuine and the chain still contains what it saw."""
    key = _usable_key(key)
    payload = {k: v for k, v in checkpoint.items() if k != "signature"}
    signature_ok = hmac.compare_digest(str(checkpoint.get("signature", "")), _sign(payload, key))
    report = verify_chain(db, hash_at_seq=payload.get("seq") if isinstance(payload.get("seq"), int) else None)
    problems = []
    if not signature_ok:
        problems.append("the checkpoint's signature is wrong: it was changed, or signed with another key")
    elif payload.get("hospital") != report["hospital"]:
        problems.append(f"the checkpoint is for hospital {payload.get('hospital')}, not {report['hospital']}")
    elif (report["head_seq"] or 0) < payload["seq"]:
        problems.append(f"the chain ends at entry {report['head_seq']}, before the checkpoint's entry {payload['seq']}: later entries were removed")
    elif report["hash_at_seq"] != payload["row_hash"]:
        problems.append(f"entry {payload['seq']} is not the entry the checkpoint recorded: the history was rewritten")
    report["checkpoint"] = {"ok": not problems, "problems": problems, "seq": payload.get("seq"), "created_at": payload.get("created_at")}
    report["ok"] = report["ok"] and not problems
    return report
