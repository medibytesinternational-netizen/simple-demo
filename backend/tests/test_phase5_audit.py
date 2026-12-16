"""Phase 5: the audit trail is append-only, hash-chained, attributable and checkable.

Runs on SQLite and PostgreSQL. Tampering is done as the table owner with the append-only triggers
switched off (`tamper`), because that is what the chain exists to catch; the triggers themselves, and the
privileges of the real restricted logins, are tested separately. Entries that were written before the chain
existed are inserted with plain SQL (an ORM insert would chain them).
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app import audit_chain, audit_verify
from app import db as db_module
from app.audit_chain import make_checkpoint, verify_checkpoint, verify_chain
from app.config import settings
from app.db import SessionLocal
from app.db_roles import audit_problems
from app.models import AuditEntry
from app.services import auth
from app.services.timeline import add_audit

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, owner_session, user
from .test_phase2_auth import CSRF, PASSWORD, _fresh_sign_in_limits, browser, sign_in  # noqa: F401
from .test_phase4_rls import A, LIVE, _refused, as_tenant, needs_pg, rls  # noqa: F401

IS_SQLITE = settings.database_url.startswith("sqlite")
KEY = "test-only-checkpoint-key-0123456789abcdef"
BACKEND = Path(__file__).resolve().parent.parent
needs_trigger = pytest.mark.skipif(not (IS_SQLITE or LIVE), reason="the append-only trigger exists on SQLite and the clinical PostgreSQL schema")


# ------------------------------------------------------------------------------------------- helpers
def act(count: int = 1, label: str = "Test") -> None:
    """Write audit entries the way the app does: add_audit, then commit."""
    with SessionLocal() as db:
        for i in range(count):
            add_audit(db, "phase5_test", "thing", f"thg_{i}", actor_name=label, after={"i": i}, meta={"note": "x"})
        db.commit()


def chained() -> list[AuditEntry]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry).where(*audit_chain._scope(), AuditEntry.seq.is_not(None)).order_by(AuditEntry.seq)))


def report() -> dict:
    with SessionLocal() as db:
        return verify_chain(db)


@contextmanager
def tamper():
    """The table owner, with the append-only triggers off. Yields run(sql, **params). What it changes stays changed."""
    if IS_SQLITE:
        try:
            with db_module.engine.begin() as conn:
                for name in ("trg_audit_no_update", "trg_audit_delete_demo_only"):
                    conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
                yield lambda sql, **params: conn.execute(text(sql), params)
        finally:
            db_module._ensure_sqlite_audit_guard()
        return
    with owner_session() as db:
        try:
            db.execute(text("SET LOCAL session_replication_role = replica"))
        except DBAPIError:
            pytest.skip("tampering needs a superuser owner login")
        yield lambda sql, **params: db.execute(text(sql), params)
        db.commit()


def where_tenant() -> str:
    return "" if IS_SQLITE else f"AND tenant_id = '{settings.tenant_id}'"


def legacy_rows(count: int) -> None:
    """Entries as they were before the chain existed: no seq, no hashes."""
    columns = "id, actor_type, actor_name, action, entity_type, entity_id, patient_id, before, after, meta, created_at"
    head, values = ("", "") if IS_SQLITE else ("tenant_id, ", f"'{settings.tenant_id}', ")
    with tamper() as run:
        for i in range(count):
            run(f"INSERT INTO audit_entries ({head}{columns}) VALUES ({values}:id, 'user', 'Old Entry', 'legacy_action', 'thing', :e, NULL, "
                f"'{{}}', '{{\"n\": {i}}}', '{{}}', :at)", id=f"aud_legacy_{i}", e=f"thg_legacy_{i}", at=f"2026-01-0{i + 1} 09:00:00")


@pytest.fixture()
def key(monkeypatch):
    monkeypatch.setattr(audit_chain, "settings", replace(settings, audit_checkpoint_key=KEY))


# ------------------------------------------------------------------------------------- the chain itself
def test_new_entries_form_a_contiguous_hash_chain_that_verifies(client):
    act(5)
    rows = chained()
    assert [r.seq for r in rows] == list(range(1, len(rows) + 1)) and len(rows) >= 6  # the demo reset's own entry, then five
    for earlier, later in zip(rows, rows[1:]):
        assert bytes(later.prev_hash) == bytes(earlier.row_hash)
    result = report()
    assert result["ok"] and result["problems"] == [] and result["chained_entries"] == len(rows)
    assert result["head_seq"] == rows[-1].seq and result["head_hash"] == bytes(rows[-1].row_hash).hex()
    assert result["legacy_entries"] == 0 and result["legacy_note"] is None


def test_demo_reset_starts_a_fresh_chain_that_verifies(client):
    act(3)
    client.headers["X-User-Id"] = ADMIN
    assert client.post("/api/demo/reset?mode=start").status_code == 200
    rows = chained()
    assert [r.action for r in rows] == ["demo_reset"] and rows[0].seq == 1  # the old chain was cleared with the rest of the demo
    assert report()["ok"]


@pytest.mark.parametrize("what", ["edit", "delete", "reorder", "gap"])
def test_an_edit_deletion_reorder_or_gap_is_found_and_reported_where_it_happened(client, what):
    act(6)
    rows = chained()
    middle, other = rows[len(rows) // 2].seq, rows[len(rows) // 2 + 1].seq
    with tamper() as run:
        if what == "edit":
            run(f"UPDATE audit_entries SET actor_name = 'Someone Else' WHERE seq = :s {where_tenant()}", s=middle)
        elif what == "delete":
            run(f"DELETE FROM audit_entries WHERE seq = :s {where_tenant()}", s=middle)
        elif what == "reorder":  # swap two entries' places in the sequence (through a free number: seq is unique)
            run(f"UPDATE audit_entries SET seq = -1 WHERE seq = :a {where_tenant()}", a=middle)
            run(f"UPDATE audit_entries SET seq = :a WHERE seq = :b {where_tenant()}", a=middle, b=other)
            run(f"UPDATE audit_entries SET seq = :b WHERE seq = -1 {where_tenant()}", b=other)
        else:  # renumbered with a hole, hashes left as they were
            run(f"UPDATE audit_entries SET seq = seq + 1000 WHERE seq >= :s {where_tenant()}", s=middle)
    result = report()
    assert result["ok"] is False and result["first_break_seq"] is not None
    codes = {p["code"] for p in result["problems"]}
    if what == "edit":
        assert result["first_break_seq"] == middle and codes == {"entry_changed"}
    elif what == "delete":
        assert result["first_break_seq"] == other and {"gap", "link_broken"} <= codes
    elif what == "reorder":
        assert result["first_break_seq"] == middle and {"link_broken", "entry_changed"} <= codes
    else:
        assert "gap" in codes and result["first_break_seq"] == middle + 1000
    assert len(result["problems"]) <= audit_chain.MAX_PROBLEMS


def test_entries_written_before_the_chain_stay_unchanged_and_are_reported_as_legacy(client):
    with tamper() as run:
        run(f"DELETE FROM audit_entries WHERE 1 = 1 {where_tenant()}")  # a blank slate (demo database)
    legacy_rows(2)

    def old_rows():
        with SessionLocal() as db:
            return [(r.id, r.actor_name, r.action, r.after, r.created_at, r.seq, r.row_hash) for r in
                    db.scalars(select(AuditEntry).where(*audit_chain._scope(), AuditEntry.seq.is_(None)).order_by(AuditEntry.id))]

    before = old_rows()
    act(2)
    assert old_rows() == before and len(before) == 2 and all(row[5] is None and row[6] is None for row in before)  # not rewritten, not backfilled
    result = report()
    assert result["ok"] and result["legacy_entries"] == 2 and result["chained_entries"] == 2 and "unchained" in result["legacy_note"]
    assert bytes(chained()[0].prev_hash).hex() == result["legacy_baseline"]  # the chain starts from a digest of the old history
    with tamper() as run:
        run(f"UPDATE audit_entries SET actor_name = 'Rewritten' WHERE id = 'aud_legacy_0' {where_tenant()}")
    result = report()
    assert result["ok"] is False and result["problems"][0]["code"] == "legacy_changed" and result["first_break_seq"] == 1


def test_concurrent_writers_each_get_their_own_place_in_one_unbroken_chain(client):
    errors, writers, per_writer = [], 8, 6

    def write(n):
        try:
            for _ in range(per_writer):
                act(1, label=f"Writer {n}")
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=write, args=(n,)) for n in range(writers)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert errors == []
    rows = chained()
    assert len([r for r in rows if r.actor_name.startswith("Writer")]) == writers * per_writer
    assert [r.seq for r in rows] == list(range(1, len(rows) + 1))
    assert report()["ok"]


def test_a_rolled_back_transaction_leaves_no_hole_in_the_sequence(client):
    with SessionLocal() as db:
        add_audit(db, "phase5_test", "thing", "thg_rollback", actor_name="Test")
        db.flush()
        db.rollback()
    act(1)
    rows = chained()
    assert [r.seq for r in rows] == list(range(1, len(rows) + 1)) and report()["ok"]


def test_a_flush_of_chosen_objects_does_not_hand_two_entries_the_same_place(client):
    """file_store.put does db.flush([row]): entries numbered by a flush that did not insert them must not be numbered twice."""
    with SessionLocal() as db:
        first = add_audit(db, "phase5_test", "thing", "thg_a", actor_name="Test")
        other = add_audit(db, "phase5_test", "thing", "thg_b", actor_name="Test")
        db.flush([first])  # numbers both, inserts one
        add_audit(db, "phase5_test", "thing", "thg_c", actor_name="Test")
        db.flush([other])
        db.commit()
    rows = chained()
    assert [r.seq for r in rows] == list(range(1, len(rows) + 1)) and report()["ok"]


# ------------------------------------------------------------------------- who and which request
def test_a_new_entry_names_the_signed_in_user_and_the_request_but_no_address_agent_or_secret(client):
    client.headers["X-User-Id"] = ADMIN
    assert client.post("/api/demo/reset?mode=start", headers={"User-Agent": "UniqueAgent/9.9"}).status_code == 200
    entry = chained()[-1]
    context = entry.meta["context"]
    assert entry.action == "demo_reset"
    assert context["user_id"] == ADMIN and context["request_method"] == "POST" and context["request_path"] == "/api/demo/reset"
    assert len(context["request_id"]) == 16 and int(context["request_id"], 16) >= 0
    flat = json.dumps(entry.meta)
    assert set(context) == {"user_id", "request_method", "request_path", "request_id"}
    assert "UniqueAgent" not in flat and "testclient" not in flat and "mb_session" not in flat
    client.post("/api/demo/reset?mode=start")
    assert chained()[-1].meta["context"]["request_id"] != context["request_id"]  # random, per request


def test_successful_sign_in_and_sign_out_are_audited_and_a_failed_attempt_is_not(browser, client):
    page = browser()
    assert sign_in(page, SENIOR, "wrong password").status_code == 401
    assert [r for r in chained() if r.action in {"sign_in", "sign_out"}] == []
    assert sign_in(page, SENIOR).status_code == 200
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert page.post("/api/auth/logout", headers=CSRF).status_code == 200  # already signed out: nothing more to record
    rows = [r for r in chained() if r.action in {"sign_in", "sign_out"}]
    assert [r.action for r in rows] == ["sign_in", "sign_out"]
    for row in rows:
        assert row.entity_type == "user" and row.entity_id == SENIOR and row.actor_name
        assert row.meta["context"]["user_id"] == SENIOR
    assert rows[0].meta["context"]["request_path"] == "/api/auth/login" and rows[1].meta["context"]["request_path"] == "/api/auth/logout"
    flat = json.dumps([r.meta for r in rows] + [r.after for r in rows] + [r.before for r in rows])
    assert PASSWORD not in flat and "mb_session" not in flat and "mb_device" not in flat


def test_a_password_change_is_audited_without_the_password(client):
    secret = "brand-new-test-password-77"
    with SessionLocal() as db:
        auth.set_password(db, NURSE, secret)
    entry = chained()[-1]
    assert (entry.action, entry.entity_type, entry.entity_id, entry.actor_type) == ("password_change", "user", NURSE, "system")
    assert entry.actor_name == "Operator command line" and "user_id" not in entry.meta.get("context", {})
    assert secret not in json.dumps([entry.before, entry.after, entry.meta])


# --------------------------------------------------------------------------------- the Admin endpoint
def test_the_verify_endpoint_is_admin_only_and_says_what_it_checked(client):
    act(2)
    for who in (SENIOR, JUNIOR, NURSE):
        assert client.get("/api/audit/verify", headers=user(who)).status_code == 403
    assert client.get("/api/audit/verify", headers={"X-User-Id": ""}).status_code == 401
    body = client.get("/api/audit/verify", headers=user(ADMIN)).json()
    assert body["ok"] and body["chained_entries"] >= 3 and body["legacy_entries"] == 0 and "hash_at_seq" not in body
    assert body["enforcement"] == ("demo_not_enforced" if IS_SQLITE or LIVE else "not_enforced")  # tests run on a demo database
    with tamper() as run:
        run(f"UPDATE audit_entries SET action = 'edited' WHERE seq = 2 {where_tenant()}")
    bad = client.get("/api/audit/verify", headers=user(ADMIN)).json()
    assert bad["ok"] is False and bad["first_break_seq"] == 2


def test_the_existing_audit_routes_still_answer_and_verify_is_not_mistaken_for_an_entity_id(client):
    assert client.get("/api/audit", headers=user(ADMIN)).status_code == 200
    assert "audit" in client.get("/api/audit/some_entity_id", headers=user(ADMIN)).json()


# ---------------------------------------------------------------------------------------- checkpoints
def test_a_checkpoint_is_signed_and_proves_the_history_it_saw(client, key):
    act(4)
    with SessionLocal() as db:
        checkpoint = make_checkpoint(db)
        assert checkpoint["seq"] == report()["head_seq"] and len(checkpoint["signature"]) == 64
        assert KEY not in json.dumps(checkpoint)
        assert verify_checkpoint(db, checkpoint)["ok"]
    act(3)  # later entries are fine: the chain only has to still contain what the checkpoint saw
    with SessionLocal() as db:
        assert verify_checkpoint(db, checkpoint)["ok"]
        for forged in ({**checkpoint, "row_hash": "00" * 32}, {**checkpoint, "seq": checkpoint["seq"] - 1},
                       {k: v for k, v in checkpoint.items() if k != "signature"}):
            result = verify_checkpoint(db, forged)
            assert result["ok"] is False and "signature" in result["checkpoint"]["problems"][0]
        assert verify_checkpoint(db, checkpoint, key="another-key-another-key-another-key-xx")["checkpoint"]["ok"] is False


def test_a_checkpoint_catches_what_the_chain_alone_cannot_a_deleted_tail(client, key):
    act(4)
    with SessionLocal() as db:
        checkpoint = make_checkpoint(db)
    with tamper() as run:  # the newest entries removed: what is left is a valid, shorter chain
        run(f"DELETE FROM audit_entries WHERE seq > :h - 2 {where_tenant()}", h=checkpoint["seq"])
    assert report()["ok"]
    with SessionLocal() as db:
        result = verify_checkpoint(db, checkpoint)
    assert result["ok"] is False and "removed" in result["checkpoint"]["problems"][0]


def test_a_history_rewritten_with_every_hash_recomputed_is_still_caught_by_the_checkpoint(client, key):
    act(4)
    with SessionLocal() as db:
        checkpoint = make_checkpoint(db)
    rows = chained()
    edited = rows[2]
    with tamper() as run:  # an attacker with write access edits an entry AND recomputes every hash after it
        run(f"UPDATE audit_entries SET actor_name = 'Forged' WHERE seq = :s {where_tenant()}", s=edited.seq)
    with SessionLocal() as db:
        prev = bytes(db.scalars(select(AuditEntry).where(*audit_chain._scope(), AuditEntry.seq == edited.seq - 1)).one().row_hash)
        new_rows = list(db.scalars(select(AuditEntry).where(*audit_chain._scope(), AuditEntry.seq >= edited.seq).order_by(AuditEntry.seq)))
    with tamper() as run:
        for row in new_rows:
            new = audit_chain.row_hash(row, row.seq, prev)
            run(f"UPDATE audit_entries SET prev_hash = :p, row_hash = :h WHERE seq = :s {where_tenant()}", p=prev, h=new, s=row.seq)
            prev = new
    assert report()["ok"]  # the chain alone is fooled: it is consistent with itself
    with SessionLocal() as db:
        result = verify_checkpoint(db, checkpoint)
    assert result["ok"] is False and "rewritten" in result["checkpoint"]["problems"][0]


def test_signing_needs_a_long_key_and_a_chain_that_verifies(client):
    act(1)
    with SessionLocal() as db:
        for short in ("", "too short"):
            with pytest.raises(ValueError, match="AUDIT_CHECKPOINT_KEY"):
                make_checkpoint(db, short)
    with tamper() as run:
        run(f"UPDATE audit_entries SET action = 'edited' WHERE seq = 1 {where_tenant()}")
    with SessionLocal() as db:
        with pytest.raises(ValueError, match="does not verify"):
            make_checkpoint(db, KEY)


def test_the_checkpoint_endpoint_and_the_command_line_verifier(client, key, tmp_path, capsys):
    act(2)
    assert all(client.get("/api/audit/checkpoint", headers=user(who)).status_code == 403 for who in (SENIOR, JUNIOR, NURSE))
    signed = client.get("/api/audit/checkpoint", headers=user(ADMIN))
    assert signed.status_code == 200 and signed.json()["signature"]
    assert audit_verify.main([]) == 0 and "VERIFIED" in capsys.readouterr().out
    saved = tmp_path / "checkpoint.json"
    assert audit_verify.main(["--export", str(saved)]) == 0 and json.loads(saved.read_text())["seq"] >= 3
    act(1)
    assert audit_verify.main(["--checkpoint", str(saved)]) == 0
    with tamper() as run:
        run(f"DELETE FROM audit_entries WHERE seq >= 3 {where_tenant()}")
    capsys.readouterr()
    assert audit_verify.main(["--checkpoint", str(saved)]) == 1
    assert "removed" in capsys.readouterr().out
    assert audit_verify.main(["--bogus"]) == 2 and audit_verify.main(["--checkpoint", str(tmp_path / "missing.json")]) == 2


def test_the_checkpoint_endpoint_says_when_no_key_is_set(client):
    assert settings.audit_checkpoint_key == ""
    assert client.get("/api/audit/checkpoint", headers=user(ADMIN)).status_code == 503


# ------------------------------------------------------------------------ the triggers and the login
@needs_trigger
def test_update_is_refused_by_the_database_and_delete_is_allowed_only_on_a_demo_database(client):
    act(2)
    with SessionLocal() as db:
        with pytest.raises(Exception, match="cannot be changed|permission denied"):  # a restricted login is refused before the trigger
            db.execute(text("UPDATE audit_entries SET actor_name = 'x'"))
    with SessionLocal() as db:  # this is a demo database: the reset needs to delete
        db.execute(text(f"DELETE FROM audit_entries WHERE 1 = 1 {where_tenant()}"))
        db.commit()
    assert chained() == []


@pytest.mark.skipif(not IS_SQLITE, reason="SQLite marker")
def test_sqlite_refuses_delete_once_marked_production_and_fails_closed_without_a_marker(client):
    act(2)
    conn = db_module.engine.connect()
    try:
        conn.execute(text("UPDATE audit_guard SET environment = 'production'"))
        with pytest.raises(Exception, match="only in a demo database"):
            conn.execute(text("DELETE FROM audit_entries"))
        with pytest.raises(Exception, match="cannot be changed"):
            conn.execute(text("UPDATE audit_entries SET action = 'x'"))
        conn.rollback()  # the marker goes back with it
    finally:
        conn.close()
    with pytest.raises(Exception, match="only be promoted from demo to production"):
        with db_module.engine.begin() as c:
            c.execute(text("UPDATE audit_guard SET environment = 'staging'"))
    with pytest.raises(Exception, match="cannot be removed"):
        with db_module.engine.begin() as c:
            c.execute(text("DELETE FROM audit_guard"))
    try:  # no marker at all (someone removed it): a delete is refused, never allowed
        with db_module.engine.begin() as c:
            c.exec_driver_sql("DROP TRIGGER trg_audit_guard_kept")
            c.exec_driver_sql("DELETE FROM audit_guard")
        with db_module.engine.connect() as c:
            with pytest.raises(Exception, match="only in a demo database"):
                c.execute(text("DELETE FROM audit_entries"))
            c.rollback()
    finally:
        db_module._ensure_sqlite_audit_guard()  # puts the triggers and the demo marker back
    with db_module.engine.connect() as c:
        assert c.execute(text("SELECT environment FROM audit_guard")).scalar() == "demo"


@needs_pg
def test_postgresql_delete_is_refused_unless_the_hospital_is_explicitly_demo(client):
    act(2)
    for environment in ("production", "staging", None):  # production; anything that is not 'demo'; no value at all
        with owner_session() as db:
            try:
                db.execute(text("ALTER TABLE tenants ALTER COLUMN environment DROP NOT NULL"))
                for name in db.execute(text("SELECT conname FROM pg_constraint WHERE conrelid = 'tenants'::regclass AND contype = 'c'")).scalars().all():
                    db.execute(text(f'ALTER TABLE tenants DROP CONSTRAINT "{name}"'))
                db.execute(text("UPDATE tenants SET environment = :e WHERE id = :t"), {"e": environment, "t": settings.tenant_id})
                with pytest.raises(DBAPIError, match="only in a demo hospital"):
                    db.execute(text("DELETE FROM audit_entries WHERE tenant_id = :t"), {"t": settings.tenant_id})
            finally:
                db.rollback()  # DDL included: the tenant is a demo again
    assert len(chained()) >= 3


@needs_pg
def test_postgresql_refuses_update_and_truncate_always_even_to_a_superuser(client):
    act(1)
    for sql in ("UPDATE audit_entries SET actor_name = 'x'", "TRUNCATE audit_entries"):
        with owner_session() as db:
            with pytest.raises(DBAPIError, match="cannot be changed or truncated"):
                db.execute(text(sql))
            db.rollback()
    assert report()["ok"]


@needs_pg
def test_the_restricted_logins_hold_only_the_audit_privileges_they_need(rls):
    for engine, can_delete in ((rls.prod, False), (rls.app, True), (rls.wide, False)):
        with as_tenant(engine, A) as conn:
            held = {p: conn.execute(text("SELECT has_table_privilege(current_user, 'audit_entries', :p)"), {"p": p}).scalar_one()
                    for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")}
            assert held == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": can_delete, "TRUNCATE": False}
            assert audit_problems(conn) == []
            conn.execute(text("INSERT INTO audit_entries (tenant_id, id, actor_type, action) VALUES (:t, :i, 'user', 'probe')"),
                         {"t": A, "i": f"aud_{secrets.token_hex(4)}"})
    _refused(rls.prod, A, "UPDATE audit_entries SET actor_name = 'x'")
    _refused(rls.app, A, "UPDATE audit_entries SET actor_name = 'x'")
    _refused(rls.app, A, "TRUNCATE audit_entries")
    _refused(rls.prod, A, "DELETE FROM audit_entries WHERE tenant_id = :t", {"t": A})
    with as_tenant(rls.app, A) as conn:  # the demo login may delete in a demo hospital...
        conn.execute(text("INSERT INTO audit_entries (tenant_id, id, actor_type, action) VALUES (:t, 'aud_del', 'user', 'probe')"), {"t": A})
        assert conn.execute(text("DELETE FROM audit_entries WHERE tenant_id = :t"), {"t": A}).rowcount >= 1
    with rls.admin.begin() as conn:
        conn.execute(text("UPDATE tenants SET environment = 'production' WHERE id = :t"), {"t": A})
        conn.execute(text("INSERT INTO audit_entries (tenant_id, id, actor_type, action) VALUES (:t, 'aud_keep', 'user', 'probe')"), {"t": A})
    try:  # ...and not once the hospital is production
        _refused(rls.app, A, "DELETE FROM audit_entries WHERE tenant_id = :t", {"t": A})
    finally:
        with rls.admin.begin() as conn:
            conn.execute(text("UPDATE tenants SET environment = 'demo' WHERE id = :t"), {"t": A})
            conn.execute(text("DELETE FROM audit_entries WHERE tenant_id = :t"), {"t": A})


@needs_pg
def test_the_start_up_check_reports_an_audit_login_that_can_update_and_a_switched_off_trigger(rls):
    with rls.admin.connect() as conn:  # a superuser can UPDATE and TRUNCATE
        assert [p.split(" audit_entries")[0] for p in audit_problems(conn)] == ["the application login can UPDATE", "the application login can TRUNCATE"]
        conn.rollback()
        try:
            conn.execute(text("ALTER TABLE audit_entries DISABLE TRIGGER trg_audit_append_only"))
            assert any("missing or disabled" in p for p in audit_problems(conn))
        finally:
            conn.rollback()
        assert not any("missing or disabled" in p for p in audit_problems(conn))
    with rls.admin.begin() as conn:
        conn.execute(text(f'GRANT UPDATE ON audit_entries TO "{rls.roles["wide"]}"'))
    try:
        with as_tenant(rls.wide, A) as conn:
            assert audit_problems(conn) == ["the application login can UPDATE audit_entries: it may only SELECT and INSERT"]
    finally:
        with rls.admin.begin() as conn:
            conn.execute(text(f'REVOKE UPDATE ON audit_entries FROM "{rls.roles["wide"]}"'))


# ------------------------------------------------------------------------ the tenant's environment
def test_the_environment_a_new_hospital_gets_comes_from_medibytes_env_and_a_conflict_stops_the_start(monkeypatch):
    for env, wanted in (("production", "production"), ("development", "demo"), ("", "demo"), ("test", "demo")):
        monkeypatch.setattr(db_module, "settings", replace(settings, medibytes_env=env))
        assert db_module.wanted_environment() == wanted
        assert db_module._environment_conflict(wanted) is None
    monkeypatch.setattr(db_module, "settings", replace(settings, medibytes_env="production"))
    for stored in ("demo", None, "staging"):
        assert "wants an audit environment of 'production'" in db_module._environment_conflict(stored)
    monkeypatch.setattr(db_module, "settings", replace(settings, medibytes_env="development"))
    assert "wants an audit environment of 'demo'" in db_module._environment_conflict("production")


def _init_database(url: str, env: str, extra: dict | None = None) -> subprocess.CompletedProcess:
    environment = {**os.environ, "DATABASE_URL": url, "MIGRATION_DATABASE_URL": "", "MEDIBYTES_ENV": env,
                   "UPLOADS_DIR": tempfile.mkdtemp(), **(extra or {})}
    return subprocess.run([sys.executable, "-c", "from app.db import init_db; init_db()"], cwd=BACKEND, env=environment,
                          capture_output=True, text=True, timeout=240)


def test_a_new_sqlite_database_is_marked_from_medibytes_env_and_is_never_flipped_silently(tmp_path):
    sqlite_only = {"CLINICAL_PG_SCHEMA": "0"}
    prod, demo = tmp_path / "prod.db", tmp_path / "demo.db"

    def marker(path):
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT environment FROM audit_guard").fetchone()[0]

    done = _init_database(f"sqlite:///{prod}", "production", sqlite_only)
    assert done.returncode == 0, done.stderr[-800:]
    assert marker(prod) == "production"
    again = _init_database(f"sqlite:///{prod}", "development", sqlite_only)
    assert again.returncode != 0 and "wants an audit environment of 'demo'" in again.stderr
    assert _init_database(f"sqlite:///{demo}", "development", sqlite_only).returncode == 0 and marker(demo) == "demo"
    refused = _init_database(f"sqlite:///{demo}", "production", sqlite_only)
    assert refused.returncode != 0 and "wants an audit environment of 'production'" in refused.stderr
    with sqlite3.connect(demo) as conn:  # a deliberate promotion works...
        conn.execute("UPDATE audit_guard SET environment = 'production'")
    assert _init_database(f"sqlite:///{demo}", "production", sqlite_only).returncode == 0
    with pytest.raises(sqlite3.DatabaseError, match="promoted from demo to production"):  # ...the other way does not
        with sqlite3.connect(demo) as conn:
            conn.execute("UPDATE audit_guard SET environment = 'demo'")


@needs_pg
def test_a_new_postgresql_hospital_is_created_from_medibytes_env_and_a_conflict_stops_the_start(rls):
    name = f"mb_env_{secrets.token_hex(5)}"
    with rls.admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        url = make_url(settings.migration_database_url or settings.database_url).set(database=name).render_as_string(hide_password=False)
        extra = {"CLINICAL_PG_SCHEMA": "1", "TENANT_ID": "env_hospital"}
        first = _init_database(url, "production", extra)  # a superuser is no production login, so it stops there, after the tenant row
        assert first.returncode != 0 and "wants an audit environment" not in first.stderr
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT set_config('app.tenant_id', 'env_hospital', false)"))
                assert conn.execute(text("SELECT environment FROM tenants WHERE id = 'env_hospital'")).scalar() == "production"
        finally:
            engine.dispose()
        again = _init_database(url, "development", extra)
        assert again.returncode != 0 and "wants an audit environment of 'demo'" in again.stderr
    finally:
        with rls.admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
