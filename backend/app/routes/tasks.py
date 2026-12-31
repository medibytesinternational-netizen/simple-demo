from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..repositories.work_items import TaskRepository
from ..services.timeline import require_open_encounter
from ..services.identity import require
from ..services.identity import acting_name, can
from ..services import policy
from ..db import get_db, utcnow
from ..models import (
    Task,
)
from ..services.timeline import (
    add_audit,
    new_id,
)
from ..services import tasks as engine
from ..services.tasks import EscalateRequest, ReopenRequest, run_escalations
from .common import (
    TaskAssignRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    _patient_encounter,
    _state,
    _task_dict,
    owned_record,
)

router = APIRouter()


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
@router.get("/tasks")
def tasks_list(
    encounter_id: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
):
    # A read changes nothing (AUD-22). Overdue work is escalated by the "task-escalation" background job.
    # The board shows one consultation of the open patient: the one named (404 if it is not theirs) or the
    # current one. The hospital aggregate reads all tasks directly for F14.
    _, encounter = _patient_encounter(db, encounter_id)
    rows = [task for task in TaskRepository(db).for_encounter(encounter.id, status=status) if engine.visible_to_actor(task)]
    rows.sort(key=engine.queue_key)
    return {"tasks": [_task_dict(task) for task in rows]}


@router.post("/tasks", dependencies=[Depends(require("manage_task"))])
def task_create(body: TaskCreateRequest, db: Session = Depends(get_db)):
    patient, encounter, _ = _state(db)
    require_open_encounter(encounter)
    owner, role, user_id = body.owner, body.assignee_role or engine.role_for_assignee(body.owner), None
    if body.assignee_user_id is not None:
        owner, role = engine.registered_assignee(db, body.assignee_user_id, body.owner, body.assignee_role)
        user_id = body.assignee_user_id.strip()
    task = Task(
        id=new_id("tsk"),
        patient_id=patient.id,
        encounter_id=encounter.id,
        title=body.title.strip(),
        detail=body.detail.strip(),
        status="accepted",
        priority=body.priority,
        due_at=utcnow() + timedelta(hours=body.due_in_hours),
        owner=owner or acting_name(),
        assigned_to=owner or acting_name(),
        assigned_user_id=user_id,
        category=body.category,
        assignee_role=role,
        queue_rank=0,
        assigned_at=utcnow(),
        assigned_by=acting_name(),
        created_by=acting_name(),
        created_at=utcnow(),
    )
    db.add(task)
    add_audit(
        db,
        "task_created",
        "task",
        task.id,
        patient.id,
        after={
            "title": task.title,
            "priority": task.priority,
            "due_at": task.due_at.isoformat(),
            "category": task.category,
            "assigned_to": task.assigned_to,
            "assignee_role": task.assignee_role,
            "assigned_user_id": task.assigned_user_id,
        },
    )
    db.commit()
    return _task_dict(task)


@router.post("/tasks/{task_id}/urgent", dependencies=[Depends(require("manage_task"))])
def task_mark_urgent(task_id: str, db: Session = Depends(get_db)):
    """Urgent button: the task turns urgent and jumps to the head of the queue."""
    task = owned_record(db, Task, task_id, "Task")
    engine.bump_urgent(db, task)
    db.commit()
    return _task_dict(task)


@router.post("/tasks/{task_id}/assign", dependencies=[Depends(require("manage_task"))])
def task_assign(task_id: str, body: TaskAssignRequest, db: Session = Depends(get_db)):
    task = owned_record(db, Task, task_id, "Task")
    previous = task.owner
    assigned, user_id = body.assigned_to.strip() or None, None
    if body.assignee_user_id is not None:
        assigned, role = engine.registered_assignee(db, body.assignee_user_id, assigned)
        user_id = body.assignee_user_id.strip()
    else:
        role = engine.role_for_assignee(assigned)  # a name outside the directory (a pharmacist, say), as before
    task.assigned_to = assigned
    task.owner = assigned
    task.assigned_user_id = user_id
    task.assignee_role = role
    task.assigned_at = utcnow() if assigned else None
    task.assigned_by = acting_name() if assigned else None
    add_audit(
        db,
        "task_assigned" if assigned else "task_unassigned",
        "task",
        task.id,
        task.patient_id,
        actor_name=acting_name(),
        before={"owner": previous},
        after={"assigned_to": assigned, "assigned_user_id": user_id},
    )
    db.commit()
    return _task_dict(task)


@router.post("/tasks/{task_id}/acknowledge", dependencies=[Depends(require("work_task"))])
def task_acknowledge(task_id: str, db: Session = Depends(get_db)):
    task = owned_record(db, Task, task_id, "Task")
    engine.require_own_task(task)
    engine.acknowledge(db, task)
    db.commit()
    return _task_dict(task)


@router.post("/tasks/{task_id}/escalate", dependencies=[Depends(require("manage_task"))])
def task_escalate(task_id: str, body: EscalateRequest, db: Session = Depends(get_db)):
    task = owned_record(db, Task, task_id, "Task")
    engine.escalate(db, task, body.reason)
    db.commit()
    return _task_dict(task)


@router.post("/tasks/escalations/run", dependencies=[Depends(require("manage_task"))])
def run_task_escalations(db: Session = Depends(get_db)):
    escalated = run_escalations(db)
    db.commit()
    return {"escalated": [_task_dict(task) for task in escalated], "count": len(escalated)}


@router.post("/tasks/{task_id}/reopen", dependencies=[Depends(require("work_task"))])
def task_reopen(task_id: str, body: ReopenRequest, db: Session = Depends(get_db)):
    task = owned_record(db, Task, task_id, "Task")
    engine.require_own_task(task)
    engine.reopen(db, task, body.reason)
    db.commit()
    return _task_dict(task)


@router.patch("/tasks/{task_id}", dependencies=[Depends(require("work_task"))])
def task_update(task_id: str, body: TaskUpdateRequest, db: Session = Depends(get_db)):
    task = owned_record(db, Task, task_id, "Task")
    if body.status == "cancelled" and can("manage_task"):
        pass  # the task manager may cancel any task; everyone else only one they work (D-AZ-10, AZ-09)
    elif task.status == "proposed" and body.status == "accepted":
        # Accepting proposed work is the task manager's decision, not the assignee's.
        if not (can("manage_task") or can("accept_tasks")):
            raise policy.refuse(policy.ROLE, f"{acting_name()} may not accept a proposed task", action="manage_task")
    else:
        engine.require_own_task(task)
    engine.change_status(db, task, body.status, reason=body.reason)
    db.commit()
    return _task_dict(task)
