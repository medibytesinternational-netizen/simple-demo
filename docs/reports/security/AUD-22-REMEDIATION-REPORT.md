# AUD-22 Remediation Report: reading the task list wrote to the database

## What was wrong
`GET /api/tasks` ran `run_escalations` and committed. Every board refresh could write, and several simultaneous reads could write duplicate `task_escalated` audit rows. The 60 second background job already does the same work.

## What changed
`routes/tasks.py`: removed the escalation and commit from the GET. Escalation is done by the `task-escalation` background job and the existing `POST /tasks/escalations/run` route (both unchanged). No feature removed.
`tests/test_f15_tasks.py::test_overdue_task_escalates_without_a_manual_sweep` used the old read-escalation; it now checks that a read does not escalate and the job does. Two more older tests relied on the same read-escalation and were changed the same way (run the job first): `test_prd_regressions.py::test_overdue_task_escalates_without_a_manual_sweep` and `test_single_doctor.py::test_overdue_escalation_still_works_with_one_role`. The full run caught them. No other existing test was changed.

## Tests
`tests/test_aud22_task_list_read_only.py` (4): reading changes nothing (no level change, no audit row); 16 simultaneous reads add no audit rows; the job still escalates once and the board then shows it; the explicit sweep route still works. On the old code the first two failed for the right reason; now 4 pass. `test_f15_tasks.py` and `test_f14_dashboard.py` pass (62 together).

## Remaining risks
- An overdue task now shows its new level up to one job interval (60 s) later, not at the next read. If the background job is off (`MEDIBYTES_BACKGROUND=0`) nothing escalates except through the sweep route.
- The job and the sweep route can still run at the same moment; each takes the task row lock from AUD-09 only where that fix applied, so a duplicate audit row from those two is possible in theory. Not tested on PostgreSQL.
