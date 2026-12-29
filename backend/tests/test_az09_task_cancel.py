"""Authorization AZ-09 (Phase 4, Step 2; decision D-AZ-10): cancelling a clinical task needs a reason.

Anyone who may work the task (require_own_task) or the task manager (manage_task) may cancel it, with a reason of
at least 10 characters, recorded in the task_status_changed audit entry. Anyone else gets 403, logged as own_task.
Cancelling stays API only; transitions, reopen and escalation are unchanged.
"""

from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditEntry, Task
from app.services import security_events

from .helpers import JUNIOR, NURSE, SENIOR, user
from .test_f15_tasks import _make

REASON = "Duplicate of the morning potassium check"


@pytest.fixture()
def denied():
    security_events.reset()
    grabbed = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(json.loads(record.getMessage()))

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [(e["rule"], e["action"], e["status"]) for e in grabbed if e["event"] == security_events.ACCESS_DENIED]
    security_events.log.removeHandler(handler)
    security_events.reset()


def _status(task_id: str) -> str:
    with SessionLocal() as db:
        return db.get(Task, task_id).status


def _changes(task_id: str) -> list[AuditEntry]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.entity_id == task_id,
                                                        AuditEntry.action == "task_status_changed")))


def _cancel(client, task_id: str, who: str, reason: str | None = None):
    body = {"status": "cancelled", **({"reason": reason} if reason is not None else {})}
    return client.patch(f"/api/tasks/{task_id}", json=body, headers=user(who))


@pytest.mark.parametrize("reason", [None, "", "   too short   "])
def test_the_assignee_cannot_cancel_without_a_reason(client, reason):
    task = _make(client)  # given to the nurse
    refused = _cancel(client, task["id"], NURSE, reason)
    assert refused.status_code == 400, refused.text
    assert "reason of at least 10 characters" in refused.json()["detail"]
    assert _status(task["id"]) == "accepted" and _changes(task["id"]) == []


def test_the_assignee_cancels_with_a_reason_and_it_is_audited(client):
    task = _make(client)
    done = _cancel(client, task["id"], NURSE, f"  {REASON}  ")
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "cancelled"
    [entry] = _changes(task["id"])
    assert entry.after["status"] == "cancelled" and entry.after["reason"] == REASON  # stored cleaned
    assert entry.before == {"status": "accepted"}


def test_someone_who_may_not_work_the_task_gets_403_and_it_is_logged(client, denied):
    task = _make(client)  # the nurse's; the Junior doctor neither owns it nor holds manage_task
    refused = _cancel(client, task["id"], JUNIOR, REASON)
    assert refused.status_code == 403, refused.text
    assert denied() == [("own_task", "work_task", 403)]
    assert _status(task["id"]) == "accepted" and _changes(task["id"]) == []


def test_the_task_manager_may_cancel_any_task_with_a_reason(client):
    task = _make(client)  # the nurse's, not the Senior's own
    assert _cancel(client, task["id"], SENIOR).status_code == 400  # the manager needs a reason too
    done = _cancel(client, task["id"], SENIOR, REASON)
    assert done.status_code == 200, done.text
    assert _changes(task["id"])[0].after["reason"] == REASON


def test_reopen_and_escalation_are_unchanged(client):
    task = _make(client)
    escalated = client.post(f"/api/tasks/{task['id']}/escalate", json={"reason": "Bed needed urgently"}, headers=user(SENIOR))
    assert escalated.status_code == 200, escalated.text
    assert _cancel(client, task["id"], NURSE, REASON).status_code == 200
    reopened = client.post(f"/api/tasks/{task['id']}/reopen", json={"reason": "Cancelled by mistake"}, headers=user(NURSE))
    assert reopened.status_code == 200 and reopened.json()["status"] == "accepted"
    # Transition rules still apply: a cancelled task cannot be cancelled again (409 before the reason matters).
    assert _cancel(client, task["id"], NURSE, REASON).status_code == 200
    assert _cancel(client, task["id"], NURSE).status_code == 409


def test_other_status_changes_need_no_reason(client):
    task = _make(client)
    assert client.post(f"/api/tasks/{task['id']}/acknowledge", headers=user(NURSE)).status_code == 200
    started = client.patch(f"/api/tasks/{task['id']}", json={"status": "in_progress"}, headers=user(NURSE))
    assert started.status_code == 200 and "reason" not in _changes(task["id"])[-1].after
