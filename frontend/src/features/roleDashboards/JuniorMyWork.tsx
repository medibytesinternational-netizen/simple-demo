import { Link } from "react-router-dom";
import { useOpenChart } from "../../components/openChart";
import { OpenOnMenu, StatusKey, StatusLabel } from "../../components/ux";
import { Box, CountTile, NextLink, OpenButton, Rows, Updated, dueLabel, patientStatus, place, plural, useMyWork, usePatientsInCare } from "./parts";
import { SortTh, TableToolbar, useTable } from "../../components/tableTools";
import { sentenceCase } from "../../components/sentenceCase";
import type { WorkPlace } from "./types";

const ABNORMAL = new Set(["high", "low"]); // the flags the lab pages already treat as abnormal

// The existing page each kind of draft is reviewed on.
const DRAFT_PAGE: Record<string, { label: string; to: string }> = {
  F1: { label: "Consultation note", to: "/notes?tab=consult" },
  F2: { label: "Admission note", to: "/notes?tab=admission" },
  F3: { label: "Ward round note", to: "/notes?tab=round" },
  F4: { label: "Progress note", to: "/notes?tab=progress" },
  F6: { label: "Medicine reconciliation", to: "/safety?tab=meds" },
  F7: { label: "ICU flow sheet", to: "/notes?tab=icu" },
  F10: { label: "Investigation request", to: "/documents?tab=requisition" },
  F11: { label: "Referral", to: "/notes?tab=referral" },
};

type Prepare = { key: string; item: string; row: WorkPlace; does: string; signs: string; action: string; to: string };

/** Junior doctor start page: "My Work". Reads only; every button opens an existing page, where the server checks the permission. */
export function JuniorMyWork() {
  const openChart = useOpenChart();
  const work = useMyWork();
  const patients = usePatientsInCare();
  const data = work.data;
  const tasks = data?.tasks || [];
  const alerts = data?.alerts || [];
  const mine = alerts.filter((alert) => alert.can_acknowledge);
  const waiting = alerts.filter((alert) => !alert.can_acknowledge).length; // critical: a senior doctor acknowledges
  const abnormal = (data?.labs || []).filter((lab) => ABNORMAL.has(String(lab.flag).toLowerCase())).length;

  // UX-13/15/16: filter and sort what is already loaded. Overdue tasks first; patients most urgent first.
  const taskTable = useTable(tasks, {
    search: (t) => `${t.title} ${t.patient_name}`,
    filters: [{ key: "status", label: "Status", get: (t) => t.status.replace(/_/g, " ") }],
    sorts: { task: (t) => t.title, patient: (t) => t.patient_name, ward: (t) => place(t), due: (t) => t.due_at, status: (t) => t.status },
    needsFirst: (t) => (t.is_overdue ? 0 : 1),
  }, { task: "Task", patient: "Patient", ward: "Ward / Bed", due: "Due", status: "Status" });
  const inCare = (patients.data?.patients || []).filter((p) => p.encounter_status === "active");
  const urgency = (r: (typeof inCare)[number]) => r.critical_alerts * 100 + r.open_alerts * 10 + r.overdue_tasks;
  const patientTable = useTable(inCare, {
    search: (r) => `${r.name} ${r.mrn || ""} ${place(r)}`,
    filters: [{ key: "status", label: "Status", get: (r) => patientStatus(r).text }],
    sorts: { name: (r) => r.name, ward: (r) => place(r), status: (r) => patientStatus(r).text, alerts: (r) => r.open_alerts, overdue: (r) => r.overdue_tasks },
    needsFirst: (r) => -urgency(r),
  }, { name: "Patient", ward: "Ward / Bed", status: "Status", alerts: "Alerts", overdue: "Overdue" });

  // What a Junior prepares; approving and signing stay with the Senior (the server enforces it).
  const prepare: Prepare[] = data ? [
    ...(data.drafts || []).map((d) => {
      const page = DRAFT_PAGE[d.feature] || { label: "MediBytes Analysis", to: "/patient" };
      return { key: `draft-${d.id}`, item: `${page.label} · draft ready`, row: d, does: "Check the draft and edit it", signs: "Senior doctor approves", action: "Open to review", to: page.to };
    }),
    ...(data.labs || []).map((l) => ({
      key: `lab-${l.event_id}`, row: l, item: `${l.name} ${l.value ?? ""} ${l.unit}`.trim() + (ABNORMAL.has(String(l.flag).toLowerCase()) ? " · abnormal" : " · to review"),
      does: "Review the result", signs: "-", action: "Open lab results", to: "/notes?tab=labs",
    })),
    ...(data.reports || []).map((r) => ({
      key: `report-${r.id}`, row: r, item: `${r.filename || "Outside report"} · OCR`, does: "Confirm the values read", signs: "-", action: "Open report", to: "/documents?tab=inbound",
    })),
    ...(data.discharges || []).map((d) => ({
      key: `discharge-${d.patient_id}`, row: d, item: "Discharge summary", does: "Generate the draft", signs: "Senior doctor signs", action: "Open discharge", to: "/discharge",
    })),
  ] : [];

  return (
    <div className="page his-dash">
      <header className="page-header">
        <div className="page-header-text">
          <h1 className="page-h1">{sentenceCase("My Work")}</h1>
          <p className="page-desc">Tasks given to junior doctors and work to prepare for the senior doctor. Open a patient to act.</p>
        </div>
        <div className="page-header-actions button-row">
          <Updated at={work.dataUpdatedAt} onRefresh={() => void work.refetch()} fetching={work.isFetching} />
          <Link className="btn" to="/patients">Patient list</Link>
        </div>
      </header>

      <Box title="Right now" purpose="Your work at this moment. Click a tile to jump to its list.">
        {data ? (
          <div className="ins-tiles">
            <CountTile label="My tasks" value={tasks.length} to="jr-tasks" note={`${tasks.filter((t) => t.is_overdue).length} overdue · given to junior doctors`} />
            <CountTile label="Alerts I can acknowledge" value={mine.length}
              note={waiting ? `warnings · ${plural(waiting, "critical alert")} wait for the senior doctor` : "warnings"}
              onClick={mine[0] ? () => openChart(mine[0].patient_id, "/safety?tab=alerts") : undefined} />
            <CountTile label="MediBytes Analysis to prepare" value={(data.drafts || []).length} to="jr-prepare" note="draft notes to check and edit before approval" />
            <CountTile label="Labs and reports to check" value={(data.labs || []).length + (data.reports || []).length} to="jr-prepare"
              note={`${plural(abnormal, "abnormal result")} · ${(data.reports || []).length} report OCR`} />
          </div>
        ) : <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty="" count={0}>{null}</Rows>}
      </Box>

      <Box id="jr-tasks" title="My tasks" purpose="Tasks given to junior doctors. The Tasks page is where you acknowledge or update them.">
        <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty={<>No tasks are given to junior doctors right now. A senior doctor assigns them on the <NextLink page="tasks">Tasks page</NextLink>.</>} count={tasks.length}>
          <TableToolbar table={taskTable} label="my tasks" />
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
        <p className="his-box-empty">Same rule as the Tasks page: only tasks given to junior doctors. Acknowledge, update and reopen on the Tasks page.</p>
      </Box>

      <Box id="jr-prepare" title="Prepare for the senior doctor" purpose="Drafts, results and reports to check before a senior doctor approves or signs.">
        <Rows loading={work.isLoading} error={work.error} onRetry={() => void work.refetch()} empty={<>Nothing to prepare right now. Drafts appear after a note or discharge summary is generated; results and reports appear on <NextLink page="labs">Lab results</NextLink> and <NextLink page="inbound">Inbound reports</NextLink>.</>} count={prepare.length}>
          <table className="table">
            <thead><tr><th>Item</th><th>Patient</th><th>What you do</th><th>Who signs</th><th /></tr></thead>
            <tbody>
              {prepare.map((p) => (
                <tr key={p.key}>
                  <td className="strong">{p.item}</td>
                  <td>{p.row.patient_name}</td>
                  <td>{p.does}</td>
                  <td className="muted">{p.signs}</td>
                  <td className="right"><OpenButton label={p.action} onClick={() => openChart(p.row.patient_id, p.to)} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </Rows>
        <p className="his-box-empty">Junior doctors draft, edit, review labs and confirm reports. Approving notes and signing discharges stay with the senior doctor (the server enforces this).</p>
      </Box>

      <Box title="Patients in care" purpose="Every admitted patient, most urgent first. Open one to act, or use Open on... to go straight to a page.">
        <Rows loading={patients.isLoading} error={patients.error} onRetry={() => void patients.refetch()} empty={<>No patients are in care. Patients appear here once admitted; see the <NextLink page="patients">Patient list</NextLink>.</>} count={inCare.length}>
          <TableToolbar table={patientTable} label="patients" refresh={{ updatedAt: patients.dataUpdatedAt, onRefresh: () => void patients.refetch(), fetching: patients.isFetching }} />
          <table className="table sticky-head">
            <thead><tr><SortTh table={patientTable} col="name">Patient</SortTh><SortTh table={patientTable} col="ward">Ward / Bed</SortTh><SortTh table={patientTable} col="status">Status</SortTh><SortTh table={patientTable} col="alerts" numeric>Alerts</SortTh><SortTh table={patientTable} col="overdue" numeric>Overdue</SortTh><th /></tr></thead>
            <tbody>
              {patientTable.shown.map((row) => {
                const status = patientStatus(row);
                return (
                  <tr key={row.patient_id}>
                    <td>{row.name}</td>
                    <td>{place(row)}</td>
                    <td><StatusLabel tone={status.tone}>{status.text}</StatusLabel></td>
                    <td className="right">{row.open_alerts}</td>
                    <td className="right">{row.overdue_tasks}</td>
                    <td className="right"><OpenButton label="Open patient" onClick={() => openChart(row.patient_id)} /><OpenOnMenu patientId={row.patient_id} patientName={row.name} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <StatusKey tones={["critical", "warning", "info", "success"]} />
        </Rows>
      </Box>
    </div>
  );
}
