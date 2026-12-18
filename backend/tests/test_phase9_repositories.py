"""Phase 9: the repositories (app/repositories/) keep the behaviour of the queries they replaced, name the hospital
explicitly, and leave transactions to the caller.

Everything here runs on SQLite and on PostgreSQL. The tenant-isolation tests need the clinical PostgreSQL schema:
they reuse Phase 4's two-hospital fixture and run each repository as the restricted application login, and also as
a superuser (which ignores row-level security), to show the explicit hospital filter holds without the policy.
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.config import settings
from app.db import SessionLocal, TenantSession, utcnow
from app.models import Alert, CreditEntry, Task
from app.repositories.credits import CreditRepository
from app.repositories.intake_captures import IntakeCaptureRepository
from app.repositories.work_items import AlertRepository, TaskRepository
from app.services import credits
from app.services.tasks import CLOSED

from .test_phase4_rls import A, B, needs_pg, rls  # noqa: F401  (the fixture: two hospitals and real logins)

PATIENT, ENCOUNTER = "pat_ravi", "enc_ipd_1"


def _task(task_id: str, *, status="accepted", rank: int | None = 0, age_minutes=0, encounter=ENCOUNTER, patient=PATIENT) -> Task:
    return Task(id=task_id, patient_id=patient, encounter_id=encounter, title=f"Title {task_id}", status=status, priority="routine",
                queue_rank=rank, created_at=utcnow() - timedelta(minutes=age_minutes))


def _alert(alert_id: str, *, age_minutes=0, encounter=ENCOUNTER, patient=PATIENT) -> Alert:
    return Alert(id=alert_id, patient_id=patient, encounter_id=encounter, rule_id="R1", dedupe_key=f"R1:{alert_id}", status="open",
                 title=alert_id, evidence_event_ids=[], created_at=utcnow() - timedelta(minutes=age_minutes))


@contextmanager
def _session():
    with SessionLocal() as db:
        yield db
        db.rollback()  # these tests never commit


# --- tasks and alerts: same answers as the queries they replaced -------------------------------------

def test_task_repository_matches_the_original_queries(client):
    with _session() as db:
        db.add_all([_task("tsk_p9_old", age_minutes=30), _task("tsk_p9_new", age_minutes=1, status="completed", rank=3),
                    _task("tsk_p9_other_enc", encounter="enc_opd_p9", rank=9)])
        db.flush()
        repo = TaskRepository(db)
        # before: select(Task).where(encounter).order_by(created desc) [+ status]
        before = list(db.scalars(select(Task).where(Task.encounter_id == ENCOUNTER).order_by(Task.created_at.desc())))
        assert [t.id for t in repo.for_encounter(ENCOUNTER)] == [t.id for t in before]
        assert [t.id for t in repo.for_encounter(ENCOUNTER, status="completed")] == [t.id for t in before if t.status == "completed"]
        assert {t.id for t in repo.for_encounter(ENCOUNTER, patient_id=PATIENT)} >= {"tsk_p9_old", "tsk_p9_new"}
        assert repo.for_encounter(ENCOUNTER, patient_id="pat_nobody") == [] and repo.for_encounter("enc_nobody") == []
        # before: select(Task).where(status.notin_(CLOSED)), and select(Task)
        assert {t.id for t in repo.not_in_status(CLOSED)} == {t.id for t in db.scalars(select(Task).where(Task.status.notin_(list(CLOSED))))}
        assert {t.id for t in repo.all()} == {t.id for t in db.scalars(select(Task))}
        # before: max(t.queue_rank or 0 for t in tasks of the encounter)
        assert repo.highest_queue_rank(ENCOUNTER) == max((t.queue_rank or 0) for t in before)
        assert repo.highest_queue_rank("enc_opd_p9") == 9


def test_highest_queue_rank_is_zero_without_tasks_or_ranks(client):
    with _session() as db:
        assert TaskRepository(db).highest_queue_rank("enc_nobody") == 0
        db.add(_task("tsk_p9_norank", rank=None, encounter="enc_p9_empty"))
        db.flush()
        assert TaskRepository(db).highest_queue_rank("enc_p9_empty") == 0


def test_alert_repository_matches_the_original_queries(client):
    with _session() as db:
        db.add_all([_alert("alr_p9_old", age_minutes=20), _alert("alr_p9_new", age_minutes=2), _alert("alr_p9_other", encounter="enc_p9_x")])
        db.flush()
        repo = AlertRepository(db)
        before = list(db.scalars(select(Alert).where(Alert.encounter_id == ENCOUNTER).order_by(Alert.created_at.desc())))
        assert [a.id for a in repo.for_encounter(ENCOUNTER)] == [a.id for a in before]
        assert {a.id for a in repo.all()} == {a.id for a in db.scalars(select(Alert))}
        assert [a.id for a in repo.for_encounter("enc_p9_x", patient_id=PATIENT)] == ["alr_p9_other"]
        assert repo.for_encounter("enc_p9_x", patient_id="pat_nobody") == []


def test_repositories_leave_the_transaction_to_the_caller(client):
    with SessionLocal() as db:
        db.add(_task("tsk_p9_rollback"))
        db.flush()
        assert [t.id for t in TaskRepository(db).for_encounter(ENCOUNTER) if t.id == "tsk_p9_rollback"] == ["tsk_p9_rollback"]  # same transaction
        db.rollback()
        assert [t for t in TaskRepository(db).for_encounter(ENCOUNTER) if t.id == "tsk_p9_rollback"] == []
    with SessionLocal() as db:  # and a duplicate id is the database's refusal, not swallowed
        db.add_all([_task("tsk_p9_dup"), _task("tsk_p9_dup")])
        with pytest.raises(Exception) as caught:
            db.flush()
        assert "tsk_p9_dup" in str(caught.value) or "UNIQUE" in str(caught.value).upper() or "duplicate" in str(caught.value).lower()


# --- credits -----------------------------------------------------------------------------------------

def test_credit_repository_spends_atomically_and_never_goes_below_zero(client):
    with _session() as db:
        repo = CreditRepository(db)
        account = repo.account(credits.DEFAULT_PACK)
        start = account.balance
        assert repo.account(credits.DEFAULT_PACK) is account  # created once
        assert repo.spend(5) == start - 5 and account.balance == start - 5  # the cached object sees the new value
        assert repo.spend(start) is None and repo.account(credits.DEFAULT_PACK).balance == start - 5  # too much: nothing changed
        assert repo.spend(start - 5) == 0 and repo.spend(1) is None
        db.rollback()  # the whole spend is the caller's transaction
    with _session() as db:
        assert repo_balance(db) == credits.status(db)["balance"]


def repo_balance(db) -> int:
    return CreditRepository(db).account(credits.DEFAULT_PACK).balance


def test_credit_ledger_is_newest_first_limited_and_clearable(client):
    with _session() as db:
        repo = CreditRepository(db)
        repo.clear_ledger()
        for i, units in enumerate((1, 2, 4)):
            repo.record(CreditEntry(id=f"crd_p9_{i}", operation="voice_note", units=units, balance_after=100 - units, feature="F1",
                                    created_at=utcnow() - timedelta(minutes=10 - i)))
        assert [e.id for e in repo.recent(2)] == ["crd_p9_2", "crd_p9_1"]
        assert [e["id"] for e in credits.status(db, recent=5)["ledger"]] == ["crd_p9_2", "crd_p9_1", "crd_p9_0"]  # the API view is unchanged
        repo.clear_ledger()
        assert repo.recent(10) == []


# --- registration intake captures: raw SQL that exists only in the clinical schema ------------------------

CLINICAL = settings.clinical_pg_schema and settings.database_url.startswith("postgresql")


def _meta(intake_id: str, kind="document") -> dict:
    return {"id": intake_id, "kind": kind, "filename": "scan.pdf", "mime": "application/pdf", "path": f"intake/{intake_id}/scan.pdf",
            "consent_by": "Dr. Test", "consent_at": "2026-10-20T09:00:00"}


@pytest.mark.skipif(CLINICAL, reason="SQLite behaviour: there is no intake_captures table")
def test_intake_capture_repository_does_nothing_on_sqlite(client):
    with _session() as db:
        repo = IntakeCaptureRepository(db)
        assert repo.available is False
        repo.record(_meta("itk_0123456789ab"))
        repo.mark_used("itk_0123456789ab", PATIENT)
        repo.clear()
        repo.purge_for([PATIENT])  # no statement is sent at all


@pytest.mark.skipif(not CLINICAL, reason="intake_captures exists only in the clinical PostgreSQL schema")
def test_intake_capture_lifecycle_duplicates_and_rollback(client):
    with SessionLocal() as db:
        repo = IntakeCaptureRepository(db)
        assert repo.available
        repo.clear()
        repo.record(_meta("itk_aaaaaaaaaaaa"))
        repo.record(_meta("itk_bbbbbbbbbbbb", kind="audio"))
        repo.mark_used("itk_aaaaaaaaaaaa", PATIENT)
        repo.mark_used("itk_missing00000", PATIENT)  # nothing to change, and no error
        rows = dict(db.execute(text("SELECT id, status FROM intake_captures ORDER BY id")).all())
        assert rows == {"itk_aaaaaaaaaaaa": "used", "itk_bbbbbbbbbbbb": rows["itk_bbbbbbbbbbbb"]} and rows["itk_bbbbbbbbbbbb"] != "used"
        with pytest.raises(IntegrityError):
            repo.record(_meta("itk_aaaaaaaaaaaa"))  # a capture id is unique
        db.rollback()
        assert db.scalar(text("SELECT count(*) FROM intake_captures")) == 0  # nothing was committed

    with SessionLocal() as db:
        repo = IntakeCaptureRepository(db)
        for i in ("itk_cccccccccccc", "itk_dddddddddddd"):
            repo.record(_meta(i))
        repo.mark_used("itk_cccccccccccc", PATIENT)
        repo.purge_for(["pat_someone_else"])  # removes the capture nobody attached; keeps the one attached to a kept patient
        assert db.scalars(text("SELECT id FROM intake_captures")).all() == ["itk_cccccccccccc"]
        repo.purge_for([PATIENT])
        assert db.scalar(text("SELECT count(*) FROM intake_captures")) == 0
        db.rollback()


# --- tenant isolation: explicit scoping, with and without row-level security -------------------------------

@contextmanager
def _as_hospital(engine, tenant, monkeypatch):
    """A session on `engine` acting for one hospital (what the app's own settings say it serves)."""
    monkeypatch.setattr(db_module, "settings", dataclasses.replace(settings, tenant_id=tenant))
    with sessionmaker(bind=engine, class_=TenantSession, autoflush=False, expire_on_commit=False)() as db:
        yield db
        db.rollback()


@needs_pg
def test_work_item_repositories_see_only_their_own_hospital_even_without_row_security(rls, monkeypatch):
    for engine, how in ((rls.app, "restricted login"), (rls.prod, "restricted login, no delete"), (rls.admin, "superuser: row security is ignored")):
        for tenant, other in ((A, B), (B, A)):
            with _as_hospital(engine, tenant, monkeypatch) as db:
                tasks, alerts = TaskRepository(db), AlertRepository(db)
                ids = {t.id: t.title for t in tasks.all() if t.id.startswith("tsk_")}
                assert ids == {"tsk_rls": f"Task of {tenant}", f"tsk_only_{tenant[-1]}": f"Only {tenant[-1].upper()}"}, (how, tenant, ids)
                assert {t.title for t in tasks.for_encounter("enc_rls")} == {f"Task of {tenant}", f"Only {tenant[-1].upper()}"}
                assert [a.title for a in alerts.all()] == [f"Alert of {tenant}"] and [a.title for a in alerts.for_encounter("enc_rls", patient_id="pat_rls")] == [f"Alert of {tenant}"]
                assert not any(other in t.title for t in tasks.all())
                assert tasks.not_in_status(["completed"]) and tasks.highest_queue_rank("enc_rls") == 0


@needs_pg
def test_credit_and_intake_repositories_touch_only_their_own_hospital(rls, monkeypatch):
    with rls.admin.begin() as conn:  # set up both hospitals' accounts, ledgers and captures (the owner, never for an assertion)
        for tenant, pack in ((A, 100), (B, 200)):
            conn.execute(text("INSERT INTO credit_account (tenant_id, id, pack_size, balance) VALUES (:t, 'default', :p, :p)"), {"t": tenant, "p": pack})
            conn.execute(text("INSERT INTO credit_ledger (tenant_id, id, operation, units, balance_after, created_at) VALUES (:t, 'crd_x', 'voice_note', 2, 98, now())"), {"t": tenant})
            conn.execute(text("INSERT INTO intake_captures (tenant_id, id, kind, filename, mime, path) VALUES (:t, 'itk_eeeeeeeeeeee', 'document', 'a.pdf', 'application/pdf', 'intake/itk_eeeeeeeeeeee/a.pdf')"), {"t": tenant})
    try:
        for engine in (rls.app, rls.admin):  # the restricted login, then the superuser
            with _as_hospital(engine, A, monkeypatch) as db:
                repo = CreditRepository(db)
                assert repo.account(5000).balance == 100 and repo.spend(10) == 90 and repo.spend(1000) is None
                assert [e.id for e in repo.recent(10)] == ["crd_x"]
                repo.clear_ledger()
                assert repo.recent(10) == []
                captures = IntakeCaptureRepository(db)
                captures.mark_used("itk_eeeeeeeeeeee", "pat_rls")
                captures.purge_for(["pat_rls"])
                captures.clear()
                db.commit()  # really changes A, so B's untouched rows prove the scoping
            with rls.admin.begin() as conn:
                assert conn.execute(text("SELECT balance FROM credit_account WHERE tenant_id = :t"), {"t": B}).scalar_one() == 200
                assert conn.execute(text("SELECT count(*) FROM credit_ledger WHERE tenant_id = :t"), {"t": B}).scalar_one() == 1
                assert conn.execute(text("SELECT count(*) FROM intake_captures WHERE tenant_id = :t"), {"t": B}).scalar_one() == 1
                assert conn.execute(text("SELECT count(*) FROM intake_captures WHERE tenant_id = :t"), {"t": A}).scalar_one() == 0
                conn.execute(text("UPDATE credit_account SET balance = 100 WHERE tenant_id = :t"), {"t": A})  # reset A for the next login
                conn.execute(text("INSERT INTO credit_ledger (tenant_id, id, operation, units, balance_after, created_at) VALUES (:t, 'crd_x', 'voice_note', 2, 98, now())"), {"t": A})
                conn.execute(text("INSERT INTO intake_captures (tenant_id, id, kind, filename, mime, path) VALUES (:t, 'itk_eeeeeeeeeeee', 'document', 'a.pdf', 'application/pdf', 'intake/itk_eeeeeeeeeeee/a.pdf')"), {"t": A})
    finally:
        with rls.admin.begin() as conn:
            for table in ("credit_ledger", "credit_account", "intake_captures"):
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id IN (:a, :b)"), {"a": A, "b": B})
