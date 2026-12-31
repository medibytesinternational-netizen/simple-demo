"""Phase 6: the performance changes keep behaviour. Each test names the change it guards.

Measurements (timings, statement counts at 300 patients) live in the Phase 6 report; these tests
check that answers are unchanged and that the new transaction/credit/file handling is correct.
"""

from __future__ import annotations

import contextlib
import hashlib
import json

import pytest
from sqlalchemy import event, select, text

from app.db import SessionLocal, engine, release_if_read_only
from app.models import CreditAccount, StoredFile
from app.routes import hospital
from app.services import credits, file_store

from .helpers import as_patient, owner_session

ADMIN = {"X-User-Id": "u_meera"}


def _register(client, n: int) -> None:
    for i in range(n):
        r = client.post("/api/patients", json={"name": f"Perf Patient {i}", "age": 30 + i, "sex": "Female", "no_known_allergies": True}, headers=ADMIN)
        assert r.status_code in (200, 201), r.text


def _dashboard(client) -> dict:
    data = client.get("/api/hospital/dashboard", headers=ADMIN).json()
    data["hospital"].pop("as_of", None)  # the clock, not data
    return json.loads(json.dumps(data, sort_keys=True, default=str))


class _Count:
    def __enter__(self):
        self.n = 0
        event.listen(engine, "before_cursor_execute", self._hit)
        return self

    def _hit(self, *args):
        self.n += 1

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._hit)


# --- 1. Dashboard: one load for the whole hospital instead of seven queries per patient -----------

def test_dashboard_is_identical_with_and_without_prefetch(client, monkeypatch):
    _register(client, 3)
    with_prefetch = _dashboard(client)
    assert len(with_prefetch["patients"]) >= 4
    monkeypatch.setattr(hospital, "prefetched", lambda db: contextlib.nullcontext())  # the original per-patient queries
    # The wrapper opens the cache, the body reads it: with no cache the body must still answer the same.
    monkeypatch.setattr(hospital, "_hospital_dashboard", _without_cache(hospital._hospital_dashboard))
    assert _dashboard(client) == with_prefetch


def _without_cache(fn):
    def run(db):
        from app.services import timeline
        # the body reads the one-load lists from the cache; give it them, but leave the per-patient readers uncached
        with timeline.prefetched(db):
            cache = db.info.pop("prefetch")
            db.info["prefetch"] = {"all": cache["all"]}
            return fn(db)
    return run


def test_dashboard_statement_count_does_not_grow_with_patients(client):
    client.get("/api/hospital/dashboard", headers=ADMIN)  # warm
    with _Count() as few:
        client.get("/api/hospital/dashboard", headers=ADMIN)
    _register(client, 6)
    with _Count() as many:
        assert client.get("/api/hospital/dashboard", headers=ADMIN).status_code == 200
    assert many.n <= few.n + 3, (few.n, many.n)  # was ~7 more statements per patient


def test_prefetch_cache_never_outlives_the_request(client):
    db = SessionLocal()
    try:
        with as_patient("pat_ravi"):
            hospital.hospital_dashboard(db)
        assert "prefetch" not in db.info
    finally:
        db.close()


# --- 2. AI call: free the connection first; charge after generation, atomically --------------------

def test_release_if_read_only_frees_a_reading_transaction():
    db = SessionLocal()
    try:
        db.execute(select(CreditAccount)).all()
        assert db.in_transaction()
        assert release_if_read_only(db) is True
        assert not db.in_transaction()
        db.execute(select(CreditAccount)).all()  # the session is still usable afterwards
    finally:
        db.close()


def test_release_if_read_only_leaves_a_writing_transaction_alone():
    db = SessionLocal()
    try:
        db.execute(text("UPDATE credit_account SET balance = balance WHERE id = 'default'"))
        assert release_if_read_only(db) is False
        assert db.in_transaction()
        db.rollback()
        db.execute(select(CreditAccount)).all()
        db.add(StoredFile(key="perf/pending.bin", content=b"x", size_bytes=1))
        assert release_if_read_only(db) is False  # pending change: ending the transaction would flush and commit it
    finally:
        db.rollback()
        db.close()


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="SQLite has no row locks to hold")
def test_release_if_read_only_leaves_a_row_lock_alone():
    db = SessionLocal()
    try:
        db.execute(select(CreditAccount).with_for_update()).all()
        assert release_if_read_only(db) is False
    finally:
        db.close()


def test_two_stale_chargers_do_not_lose_a_charge(client):
    """Both read the same balance first (as a slow model call between read and charge would); both charges count."""
    start = client.get("/api/credits").json()["balance"]
    a, b = SessionLocal(), SessionLocal()
    try:
        with as_patient("pat_ravi"):
            credits._account(a), credits._account(b)
            credits.charge(b, "discharge_summary"); b.commit()
            credits.charge(a, "discharge_summary"); a.commit()
    finally:
        a.close(); b.close()
    assert client.get("/api/credits").json()["balance"] == start - 2 * credits.SCHEDULE["discharge_summary"]


def test_exhausted_pack_is_refused_the_same_way_and_not_charged(client):
    with owner_session() as owner:
        owner.execute(text("UPDATE credit_account SET balance = 3 WHERE id = 'default'")); owner.commit()
    db = SessionLocal()
    try:
        with pytest.raises(credits.CreditsExhausted) as early:
            credits.ensure_enough(db, "discharge_summary")
        with pytest.raises(credits.CreditsExhausted) as late, as_patient("pat_ravi"):
            credits.charge(db, "discharge_summary")
        assert str(early.value) == str(late.value) == "Discharge summary needs 5 credits; 3 left. Add a pack to continue."
    finally:
        db.rollback(); db.close()
    assert client.get("/api/credits").json()["balance"] == 3
    r = client.post("/api/discharge/generate")
    assert r.status_code == 402, r.text


def test_discharge_ledger_entry_records_mode_and_call(client):
    assert client.post("/api/discharge/generate").status_code == 200
    entry = client.get("/api/credits", headers=ADMIN).json()["ledger"][0]  # the ledger is the Admin's
    assert entry["operation"] == "discharge_summary" and entry["units"] == 5 and entry["feature"] == "F9"
    assert entry["mode"] and entry["llm_call_id"]


# --- 3. File storage: bytes not read back as hex, old bytes not loaded on re-save ------------------

def _stored(key: str) -> StoredFile | None:
    with owner_session() as owner:
        return owner.scalars(select(StoredFile).where(StoredFile.key == key)).first()


def test_file_round_trips_exactly_and_resave_replaces():
    data = bytes(range(256)) * 4096  # 1 MiB, every byte value
    other = data[::-1]
    db = SessionLocal()
    try:
        file_store.put(db, "perf/round.bin", data, "application/octet-stream")
        db.commit()
        assert file_store.get(db, "perf/round.bin") == data
        file_store.put(db, "perf/round.bin", other)
        assert file_store.get(db, "perf/round.bin") == other  # uncommitted re-save is visible to the same session
        db.commit()
        row = db.get(StoredFile, "perf/round.bin")
        assert (row.size_bytes, row.sha256) == (len(other), hashlib.sha256(other).hexdigest())
        assert file_store.get(db, "perf/missing.bin") is None
        assert file_store.get(db, None) is None
    finally:
        file_store.delete(db, "perf/round.bin")  # a demo reset keeps stored files; the PostgreSQL coverage capture copies leftovers into every later snapshot
        db.commit()
        db.close()


def test_resave_does_not_load_the_old_bytes():
    db = SessionLocal()
    try:
        file_store.put(db, "perf/lazy.bin", b"a" * 100_000, "application/octet-stream")
        db.commit()
        seen: list[str] = []
        event.listen(engine, "before_cursor_execute", lambda c, cur, stmt, *a: seen.append(stmt))
        file_store.put(db, "perf/lazy.bin", b"b" * 100_000)
        db.commit()
        selects = [s for s in seen if s.lstrip().upper().startswith("SELECT") and "stored_files" in s]
        assert selects and all("stored_files.content" not in s for s in selects), selects
        assert file_store.get(db, "perf/lazy.bin") == b"b" * 100_000
    finally:
        file_store.delete(db, "perf/lazy.bin")  # same reason as above
        db.commit()
        db.close()
