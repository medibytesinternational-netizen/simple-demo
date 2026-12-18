import { Link } from "react-router-dom";
import { useOpenChart } from "../../components/openChart";
import { OpenOnMenu, StatusKey, StatusLabel } from "../../components/ux";
import { Box, CountTile, NextLink, OpenButton, Rows, Updated, dueLabel, patientStatus, place, plural, useMyWork, usePatientsInCare } from "./parts";
import { SortTh, TableToolbar, useTable } from "../../components/tableTools";
import { sentenceCase } from "../../components/sentenceCase";

/** Nurse start page: "My Shift". Reads only; every button opens an existing page, where the server checks the permission. */
export function NurseMyShift() {
  const openChart = useOpenChart();
  const work = useMyWork();
  const patients = usePatientsInCare();
  const data = work.data;
  const tasks = data?.tasks || [];
  const alerts = data?.alerts || [];
  const mine = alerts.filter((alert) => alert.can_acknowledge).length;
  // No nurse-to-ward or nurse-to-patient assignment exists, so the list is every patient in care, by ward.
  const inCare = [...(patients.data?.patients || [])]
    .filter((p) => p.encounter_status === "active")
    .sort((a, b) => (a.ward || "").localeCompare(b.ward || "") || (a.bed || "").localeCompare(b.bed || "", undefined, { numeric: true }));
  const wards = [...new Set(inCare.map((p) => p.ward).filter(Boolean))];

  // UX-13/15/16: filter and sort what is already loaded. Overdue tasks first, alerts the nurse can act on first, patients in ward and bed order.
  const taskTable = useTable(tasks, {
    search: (t) => `${t.title} ${t.patient_name}`,
    filters: [{ key: "status", label: "Status", get: (t) => t.status.replace(/_/g, " ") }],
    sorts: { task: (t) => t.title, patient: (t) => t.patient_name, ward: (t) => place(t), due: (t) => t.due_at, status: (t) => t.status },
    needsFirst: (t) => (t.is_overdue ? 0 : 1),
  }, { task: "Task", patient: "Patient", ward: "Ward / Bed", due: "Due", status: "Status" });
  const alertTable = useTable(alerts, {
    search: (a) => `${a.title} ${a.patient_name}`,
    filters: [{ key: "severity", label: "Severity", get: (a) => (a.severity === "critical" ? "Critical" : "Warning") }],
    sorts: { alert: (a) => a.title, patient: (a) => a.patient_name, severity: (a) => (a.severity === "critical" ? 0 : 1) },
    needsFirst: (a) => (a.can_acknowledge ? 0 : 1),
  }, { alert: "Alert", patient: "Patient", severity: "Severity" });
  const patientTable = useTable(inCare, {
    search: (r) => `${r.name} ${r.mrn || ""} ${place(r)}`,
    filters: [{ key: "ward", label: "Ward", get: (r) => r.ward || null }, { key: "status", label: "Status", get: (r) => patientStatus(r).text }],
    sorts: { ward: (r) => place(r), name: (r) => r.name, status: (r) => patientStatus(r).text },
  }, { ward: "Ward / Bed", name: "Patient", status: "Status" });

  return (
    <div className="page his-dash">
      <header className="page-header">
        <div className="page-header-text">
          <h1 className="page-h1">{sentenceCase("My Shift")}</h1>
          <p className="page-desc">Nursing tasks, alerts to check and patients by ward. Open a patient to record care.</p>
        </div>
        <div className="page-header-actions button-row">
          <Updated at={work.dataUpdatedAt} onRefresh={() => void work.refetch()} fetching={work.isFetching} />
          <Link className="btn" to="/patients">Patient list</Link>
        </div>
      </header>

      <Box title="Right now" purpose="Your shift at this moment. Click a tile to jump to its list.">
        {data ? (
          <div className="ins-tiles">
            <CountTile label="My nursing tasks" value={tasks.length} to="nr-tasks" note={`${tasks.filter((t) => t.is_overdue).length} overdue · given to nurses`} />
            <CountTile label="Alerts I can acknowledge" value={mine} to="nr-alerts" note="warning alerts · critical alerts go to the senior doctor" />
            <CountTile label="Patients in care" value={inCare.length} to="nr-patients" note={wards.length ? `${plural(wards.length, "ward")}: ${wards.join(" · ")}` : "none admitted"} />
            <CountTile label="Doses recorded today" value={data.doses_today ?? 0} note="given, held or refused · all patients, from medicine records" />
          </div>
        ) : <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty="" count={0}>{null}</Rows>}
      </Box>

      <Box id="nr-tasks" title="My nursing tasks" purpose="Tasks given to nurses. The Tasks page is where you acknowledge or update them.">
        <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty={<>No tasks are given to nurses right now. A senior doctor assigns them on the <NextLink page="tasks">Tasks page</NextLink>.</>} count={tasks.length}>
          <TableToolbar table={taskTable} label="my tasks" refresh={{ updatedAt: work.dataUpdatedAt, onRefresh: () => void work.refetch(), fetching: work.isFetching }} />
          <table className="table sticky-head">
            <thead><tr><SortTh table={taskTable} col="task">Task</SortTh><SortTh table={taskTable} col="patient">Patient</SortTh><SortTh table={taskTable} col="ward">Ward / Bed</SortTh><SortTh table={taskTable} col="due">Due</SortTh><SortTh table={taskTable} col="status">Status</SortTh><th /></tr></thead>
            <tbody>
              {taskTable.shown.map((task) => {
                const due = dueLabel(task.due_at, data!.as_of);
                return (
                  <tr key={task.id}>
                    <td className="strong">{task.title}</td>
                    <td>{task.patient_name}</td>
                    <td>{place(task)}</td>
                    <td className={due.overdue ? "strong his-tone-critical" : ""}>{due.text}</td>
                    <td>{task.status.replace(/_/g, " ")}</td>
                    <td className="right"><OpenButton label="Open in Tasks" onClick={() => openChart(task.patient_id, "/tasks")} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Rows>
      </Box>

      <div className="his-dash-cols">
        <Box id="nr-alerts" title="Alerts to check" purpose="Open alerts across patients. You acknowledge warnings; a senior doctor acknowledges critical ones.">
          <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty={<>No open alerts. Safety checks run by themselves when orders, results or notes change; see <NextLink page="alerts">Clinical alerts</NextLink>.</>} count={alerts.length}>
            <TableToolbar table={alertTable} label="alerts" />
            <table className="table sticky-head">
              <thead><tr><SortTh table={alertTable} col="alert">Alert</SortTh><SortTh table={alertTable} col="patient">Patient</SortTh><SortTh table={alertTable} col="severity">Severity</SortTh><th /></tr></thead>
              <tbody>
                {alertTable.shown.map((alert) => (
                  <tr key={alert.id}>
                    <td className="strong">{alert.title}</td>
                    <td>{alert.patient_name}</td>
                    <td><StatusLabel tone={alert.severity === "critical" ? "critical" : "warning"}>{alert.severity === "critical" ? "Critical" : "Warning"}</StatusLabel></td>
                    <td className="right">
                      {alert.can_acknowledge
                        ? <OpenButton label="Open in Clinical alerts" onClick={() => openChart(alert.patient_id, "/safety?tab=alerts")} />
                        : <span className="his-tone-critical strong">Senior doctor acknowledges</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Rows>
          <p className="his-box-empty">Nurses acknowledge warnings on the Clinical alerts page. The server refuses a nurse acknowledging a critical alert.</p>
        </Box>

        <Box id="nr-patients" title="Patients by ward" purpose="Every admitted patient in ward and bed order. Record care from the row.">
          <Rows loading={patients.isLoading} error={patients.error} onRetry={() => void patients.refetch()} empty={<>No patients are in care. See the <NextLink page="patients">Patient list</NextLink>.</>} count={inCare.length}>
            <TableToolbar table={patientTable} label="patients" refresh={{ updatedAt: patients.dataUpdatedAt, onRefresh: () => void patients.refetch(), fetching: patients.isFetching }} />
            <table className="table sticky-head">
              <thead><tr><SortTh table={patientTable} col="ward">Ward / Bed</SortTh><SortTh table={patientTable} col="name">Patient</SortTh><SortTh table={patientTable} col="status">Status</SortTh><th /></tr></thead>
              <tbody>
                {patientTable.shown.map((row) => {
                  const status = patientStatus(row);
                  return (
                    <tr key={row.patient_id}>
                      <td>{place(row)}</td>
                      <td>{row.name}</td>
                      <td><StatusLabel tone={status.tone}>{status.text}</StatusLabel></td>
                      <td className="right">
                        <span className="button-row">
                          <OpenButton label="Open patient" onClick={() => openChart(row.patient_id)} />
                          <OpenButton label="Record a dose" onClick={() => openChart(row.patient_id, "/safety?tab=meds")} />
                          <OpenButton label="Record a reading" onClick={() => openChart(row.patient_id, "/notes?tab=icu")} />
                          <OpenOnMenu patientId={row.patient_id} patientName={row.name} />
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <StatusKey tones={["critical", "warning", "info", "success"]} />
          </Rows>
          <p className="his-box-empty">Record a dose opens Medicine check, Record a reading opens the ICU flow sheet. Progress notes can be dictated after a doctor records the patient's consent.</p>
        </Box>
      </div>
    </div>
  );
}
