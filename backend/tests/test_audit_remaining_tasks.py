"""F-19: reopening a completed task supersedes its "task completed" chart entry."""

from __future__ import annotations

from app.db import SessionLocal
from app.models import Task, TimelineEvent

REASON = "Result was entered on the wrong patient"


def _complete(client, tid: str) -> None:
    assert client.post(f"/api/tasks/{tid}/acknowledge").status_code == 200
    assert client.patch(f"/api/tasks/{tid}", json={"status": "completed"}).status_code == 200


def _stored(tid: str) -> tuple[str | None, dict[str, str]]:
    """The task's completion_event_id and the status of each of its task_completed events."""
    db = SessionLocal()
    try:
        events = db.query(TimelineEvent).filter(TimelineEvent.type == "task_completed").all()
        return db.get(Task, tid).completion_event_id, {
            e.id: e.status for e in events if (e.payload or {}).get("task_id") == tid
        }
    finally:
        db.close()


def test_reopen_supersedes_the_completion_entry_and_recompletion_writes_a_fresh_one(client):
    response = client.post("/api/tasks", json={"title": "F-19 task", "owner": "Nurse Anita Rao"})
    assert response.status_code == 200, response.text
    tid = response.json()["id"]

    _complete(client, tid)
    first, events = _stored(tid)
    assert first and events == {first: "approved"}

    assert client.post(f"/api/tasks/{tid}/reopen", json={"reason": REASON}).status_code == 200
    cleared, events = _stored(tid)
    assert cleared is None
    assert events == {first: "superseded"}
    entry = [r for r in client.get(f"/api/audit/{tid}").json()["audit"] if r["action"] == "task_reopened"][0]
    assert entry["before"]["completion_event_id"] == first
    db = SessionLocal()
    patient = db.get(Task, tid).patient_id
    db.close()
    timeline = client.get(f"/api/patients/{patient}/timeline", params={"types": "task_completed"}).json()
    shown = [e for e in timeline["events"] if e["id"] == first]
    assert [e["status"] for e in shown] == ["superseded"]

    _complete(client, tid)
    second, events = _stored(tid)
    assert second and second != first
    assert events == {first: "superseded", second: "approved"}


def test_reopening_a_cancelled_task_has_no_chart_entry_to_touch(client):
    tid = client.post("/api/tasks", json={"title": "F-19 cancelled", "owner": "Nurse Anita Rao"}).json()["id"]
    assert client.patch(f"/api/tasks/{tid}", json={"status": "cancelled"}).status_code == 200
    assert client.post(f"/api/tasks/{tid}/reopen", json={"reason": REASON}).status_code == 200
    assert _stored(tid) == (None, {})


def test_the_day_progress_list_drops_the_superseded_completion(client):
    """Review follow-up: a reopened task's old "Completed task" entry no longer shows as pending work."""
    tid = client.post("/api/tasks", json={"title": "F-19 progress", "owner": "Nurse Anita Rao"}).json()["id"]
    _complete(client, tid)
    first, _ = _stored(tid)
    db = SessionLocal()
    patient = db.get(Task, tid).patient_id
    db.close()

    def listed():
        return {n["id"]: n["state"] for n in client.get(f"/api/patients/{patient}/progress").json()["daily"]["notes"]}

    assert listed().get(first) == "verified"
    assert client.post(f"/api/tasks/{tid}/reopen", json={"reason": REASON}).status_code == 200
    assert first not in listed()
    _complete(client, tid)
    second, _ = _stored(tid)
    assert listed().get(second) == "verified" and first not in listed()
