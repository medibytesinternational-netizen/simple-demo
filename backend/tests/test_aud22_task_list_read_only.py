"""AUD-22: reading the task list writes nothing. Escalation is done by the background job (and the explicit sweep route)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app import background
from app.db import SessionLocal
from app.models import AuditEntry

from .helpers import ADMIN, user
from .test_f15_tasks import _audit, _make, _row


def _audit_count() -> int:
    db = SessionLocal()
    try:
        return db.scalar(select(func.count(AuditEntry.id)))
    finally:
        db.close()


def test_reading_the_board_does_not_escalate_or_audit(client):
    task = _make(client, due_in_hours=-9)
    before = _audit_count()
    for _ in range(3):
        assert client.get("/api/tasks").status_code == 200
    assert _row(task["id"])["level"] == 0
    assert _audit(client, task["id"], "task_escalated") == []
    assert _audit_count() == before


def test_many_simultaneous_reads_write_no_duplicate_escalation_rows(client):
    task = _make(client, due_in_hours=-9)
    before = _audit_count()
    with ThreadPoolExecutor(8) as pool:
        statuses = list(pool.map(lambda _: client.get("/api/tasks").status_code, range(16)))
    assert set(statuses) == {200}
    assert _audit(client, task["id"], "task_escalated") == []
    assert _audit_count() == before


def test_the_job_still_escalates_once_and_the_board_then_shows_it(client):
    task = _make(client, due_in_hours=-9)
    assert background.run_job("task-escalation") >= 1
    assert _row(task["id"])["level"] == 2
    shown = {t["id"]: t for t in client.get("/api/tasks").json()["tasks"]}[task["id"]]
    assert shown["escalation_level"] == 2 and shown["escalation_reason"].startswith("Automatically escalated after")
    background.run_job("task-escalation")
    assert len(_audit(client, task["id"], "task_escalated")) == 1  # raised once, not again


def test_the_explicit_sweep_route_still_works(client):
    task = _make(client, due_in_hours=-9)
    response = client.post("/api/tasks/escalations/run")
    assert response.status_code == 200 and response.json()["count"] >= 1
    assert _row(task["id"])["level"] == 2
