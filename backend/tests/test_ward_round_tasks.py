"""Ward-round tasking: the senior doctor hands tasks to a junior doctor, a nurse or themself.

Covers role-based viewing (Admin and the senior doctor see every task; others see their own role's),
role-restricted work, the urgent button (head of the queue), investigation categories and the chart
entry written when a task is finished. Admin views tasks but no longer creates or manages them.
"""

from __future__ import annotations

ADMIN = {"X-User-Id": "u_meera"}
SENIOR = {"X-User-Id": "u_arjun"}
JUNIOR = {"X-User-Id": "u_kiran"}
NURSE = {"X-User-Id": "u_anita"}


def _create(client, **body) -> dict:
    payload = {"title": "Ward round task", **body}
    response = client.post("/api/tasks", json=payload, headers=SENIOR)
    assert response.status_code == 200, response.text
    return response.json()


def _ids(client, headers) -> list[str]:
    response = client.get("/api/tasks", headers=headers)
    assert response.status_code == 200, response.text
    return [task["id"] for task in response.json()["tasks"]]


def test_senior_assigns_tasks_with_role_category_and_priority(client):
    task = _create(client, title="CT head", owner="Dr. Arjun Rao", assignee_role="senior_doctor", category="ct", priority="urgent")
    assert task["assignee_role"] == "senior_doctor"
    assert task["category"] == "ct"
    assert task["priority"] == "urgent"


def test_role_is_inferred_from_the_assignee_name(client):
    assert _create(client, owner="Nurse Anita Rao")["assignee_role"] == "nurse"
    assert _create(client, owner="Dr. Arjun Rao")["assignee_role"] == "senior_doctor"


def test_each_role_sees_only_its_own_tasks_while_admin_and_the_senior_see_all(client):
    for_senior = _create(client, title="MRI spine", owner="Dr. Arjun Rao", category="mri")["id"]
    for_junior = _create(client, title="Chase culture", owner="Dr. Kiran Patel")["id"]
    for_nurse = _create(client, title="Wound dressing", owner="Nurse Anita Rao")["id"]
    every = {for_senior, for_junior, for_nurse}

    assert every <= set(_ids(client, ADMIN))
    assert every <= set(_ids(client, SENIOR))  # the senior doctor manages tasks, so sees them all
    junior = set(_ids(client, JUNIOR))
    nurse = set(_ids(client, NURSE))
    assert for_junior in junior and not {for_senior, for_nurse} & junior
    assert for_nurse in nurse and not {for_senior, for_junior} & nurse


def test_staff_cannot_work_another_roles_task(client):
    for_senior = _create(client, owner="Dr. Arjun Rao")["id"]
    refused = client.post(f"/api/tasks/{for_senior}/acknowledge", headers=NURSE)
    assert refused.status_code == 403


def test_staff_cannot_work_another_roles_task_even_the_senior(client):
    for_nurse = _create(client, owner="Nurse Anita Rao")["id"]
    assert client.post(f"/api/tasks/{for_nurse}/acknowledge", headers=SENIOR).status_code == 403
    assert client.post(f"/api/tasks/{for_nurse}/acknowledge", headers=JUNIOR).status_code == 403


def test_only_the_senior_creates_tasks_or_marks_them_urgent(client):
    task = _create(client, owner="Nurse Anita Rao")["id"]
    for who in (ADMIN, JUNIOR, NURSE):
        assert client.post("/api/tasks", json={"title": "Self task"}, headers=who).status_code == 403
        assert client.post(f"/api/tasks/{task}/urgent", headers=who).status_code == 403


def test_urgent_button_moves_a_task_to_the_head_of_the_queue(client):
    first = _create(client, title="Normal one", owner="Nurse Anita Rao")["id"]
    last = _create(client, title="Normal two", owner="Nurse Anita Rao", due_in_hours=72)["id"]
    response = client.post(f"/api/tasks/{last}/urgent", headers=SENIOR)
    assert response.status_code == 200, response.text
    assert response.json()["priority"] == "urgent"
    queue = _ids(client, NURSE)
    assert queue[0] == last
    assert queue.index(last) < queue.index(first)


def test_finished_task_is_written_to_the_patient_chart(client):
    task = _create(client, title="Repeat potassium", owner="Nurse Anita Rao", category="lab")["id"]
    assert client.post(f"/api/tasks/{task}/acknowledge", headers=NURSE).status_code == 200
    done = client.patch(f"/api/tasks/{task}", json={"status": "completed"}, headers=NURSE)
    assert done.status_code == 200, done.text
    event_id = done.json()["completion_event_id"]
    assert event_id

    timeline = client.get("/api/patients/pat_ravi/timeline", headers=ADMIN).json()["events"]
    event = next(item for item in timeline if item["id"] == event_id)
    assert event["type"] == "task_completed"
    assert "Lab report" in event["title"]
    assert event["author_name"] == "Nurse Anita Rao"
