import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { get } from "../api";
import { parseHospitalDateTime } from "../dates";
import type { Alert, AppTask, DocumentSummary, Draft, InvestigationRequest, Meta } from "../types";
import type { F14Dashboard, F14Row } from "../features/f14/types";
import { useOpenChart } from "../components/openChart";
import { ALL_ITEMS } from "../components/modules";
import { canSee, currentRole } from "../components/roles";
import { SortTh, TableToolbar, useTable } from "../components/tableTools";
import { OpenOnMenu, StatusKey, StatusLabel } from "../components/ux";
import { WARDS } from "../components/wards";
import { Banner, Skeleton } from "../components/ui";
import { JuniorMyWork } from "../features/roleDashboards/JuniorMyWork";
import { NurseMyShift } from "../features/roleDashboards/NurseMyShift";
import { CountTile, NextLink, PreviewNotice, Updated, dueLabel, isPreviewGap, patientStatus, place, useMyWork } from "../features/roleDashboards/parts";
import { sentenceCase } from "../components/sentenceCase";
import { useCan } from "../session";
import { Icon } from "../components/icons";
import { RightNow } from "../features/insights/RightNow";
import { asOf } from "../features/insights/state";
import type { Overview } from "../features/insights/types";

type Row = F14Row;
type Referral = { id: string; specialty: string; status: string };

// Only the primary synthetic patient has a full clinical chart in the current data.
const CHART_PATIENT_ID = "pat_ravi";
const openChartAvailable = (row: Row) => row.browsable !== false;
const PENDING_DRAFT = new Set(["draft_ready", "human_edited", "model_unavailable"]);
// Draft-producing modules; the hospital view only counts them; review happens inside the patient.
const DRAFT_FEATURES = ["F1", "F2", "F3", "F4", "F7", "F11", "F6", "F9", "F10"];

type Attention = {
  key: string;
  tone: "critical" | "warning" | "info";
  tag: string;
  title: string;
  detail: string;
  patient?: Row;
  rank: number;
  /** UX-03: the page this row is about, named on its button. Only set when the role may open that page. */
  dest?: { label: string; to: string };
};

// UX-03: a pending draft opens on the page of the feature that produced it.
const DRAFT_PAGE: Record<string, { nav: string; label: string }> = {
  F1: { nav: "consult", label: "Open note to review" }, F2: { nav: "admission", label: "Open note to review" },
  F3: { nav: "round", label: "Open note to review" }, F4: { nav: "progress", label: "Open note to review" },
  F6: { nav: "meds", label: "Open draft to review" }, F7: { nav: "icu", label: "Open draft to review" },
  F9: { nav: "discharge", label: "Open draft to review" }, F10: { nav: "requisition", label: "Open draft to review" },
  F11: { nav: "referral", label: "Open draft to review" },
};
/** The destination for a role, or nothing when that role has no such page (the row then keeps its plain Open patient). */
function destination(nav: string, label: string): Attention["dest"] {
  const role = currentRole();
  const item = ALL_ITEMS.find((candidate) => candidate.id === nav);
  return role && item && canSee(role, nav) ? { label, to: item.to } : undefined;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function overdueBy(due: string | null | undefined, now?: string) {
  if (!due || !now) return "";
  const nowTime = parseHospitalDateTime(now)?.getTime();
  const dueTime = parseHospitalDateTime(due)?.getTime();
  if (nowTime === undefined || dueTime === undefined) return "";
  const minutes = Math.round((nowTime - dueTime) / 60000);
  if (minutes <= 0) return "";
  return minutes < 60 ? `${minutes} min overdue` : `${Math.round(minutes / 60)} h overdue`;
}

/** The Admin (view_insights) gets the Right now band and Pending work; the Senior doctor gets the sign-off dashboard;
 * the Junior doctor and the Nurse have their own start pages (My Work, My Shift). */
export function DashboardPage() {
  const role = currentRole();
  const admin = useCan("view_insights") || role === "admin"; // the role is known at once; the permission only once /meta has loaded
  if (role === "junior") return <JuniorMyWork />;
  if (role === "nurse") return <NurseMyShift />;
  return <HospitalDashboard admin={admin} />;
}

// Senior only: the hospital's sign-offs, each filtering the Patients table to the patients it counts.
type SignOff = "drafts" | "discharges" | "critical" | "reports";
const SIGN_OFF_LABEL: Record<SignOff, string> = { drafts: "MediBytes Analysis to approve", discharges: "Discharges to sign", critical: "Critical alerts to acknowledge", reports: "Reports to confirm" };
const SIGN_OFF_MATCH: Record<SignOff, (row: Row) => boolean> = {
  drafts: (row) => row.pending_drafts > 0,
  discharges: (row) => row.draft_discharges > 0,
  critical: (row) => row.critical_alerts > 0,
  reports: (row) => row.pending_documents > 0,
};
// The queues that stay as plain counts for the Senior; the others moved into the sign-off band, the task queue and the Patients table.
const OTHER_QUEUES = ["referrals", "requests", "meds"];

// Pending work for the Admin: the queues that did not move into Right now.
const PENDING_WORK = ["documents", "referrals", "requests", "discharge", "meds"];

function HospitalDashboard({ admin }: { admin: boolean }) {
  const openChart = useOpenChart();
  const queryClient = useQueryClient();
  const [signOff, setSignOff] = useState<SignOff | null>(null);
  const myWork = useMyWork(!admin);
  const overview = useQuery<Overview>({ queryKey: ["insights-overview"], queryFn: () => get("/insights/overview"), enabled: admin });
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta") });
  const dashboard = useQuery<F14Dashboard>({ queryKey: ["hospital-dashboard"], queryFn: () => get("/hospital/dashboard") });
  const alerts = useQuery<{ alerts: Alert[] }>({ queryKey: ["alerts"], queryFn: () => get("/alerts") });
  const tasks = useQuery<{ tasks: AppTask[] }>({ queryKey: ["tasks"], queryFn: () => get("/tasks") });
  const documents = useQuery<{ documents: DocumentSummary[] }>({ queryKey: ["documents"], queryFn: () => get("/documents") });
  const referrals = useQuery<{ referrals: Referral[] }>({ queryKey: ["referrals"], queryFn: () => get("/referrals") });
  const requests = useQuery<{ requests: InvestigationRequest[] }>({ queryKey: ["investigation-requests"], queryFn: () => get("/investigation-requests") });
  const drafts = useQueries({
    queries: DRAFT_FEATURES.map((feature) => ({ queryKey: ["drafts", feature], queryFn: () => get<{ drafts: Draft[] }>(`/drafts?feature=${feature}&limit=1`) })),
  });

  const now = meta.data?.demo_now;
  const data = dashboard.data;
  const summary = data?.summary;
  const rows = data?.patients || [];
  const primary = rows.find((row) => row.patient_id === CHART_PATIENT_ID);
  const firstCritical = (alerts.data?.alerts || []).find((alert) => alert.status === "open" && alert.severity === "critical");
  const draftsPending = DRAFT_FEATURES.filter((_, i) => drafts[i].data?.drafts?.some((draft) => PENDING_DRAFT.has(draft.status))).length;
  const pendingDraftCount = (summary?.pending_drafts ?? 0) || draftsPending;

  // Opening a patient is the only way into clinical tabs from here.
  const openPatient = (row?: Row) => {
    if (!row) return null;
    return openChartAvailable(row)
      ? { label: "Open patient", onClick: () => openChart(row.patient_id) }
      : { label: "View summary", to: `/patients?patient=${encodeURIComponent(row.patient_id)}` };
  };

  // ---------- Needs attention: one row per patient problem, hospital-wide ----------
  const attention: Attention[] = [];
  rows.filter((row) => row.encounter_status !== "discharged").forEach((row) => {
    const isPrimary = row.patient_id === CHART_PATIENT_ID;
    if (row.critical_alerts) {
      attention.push({
        key: `critical-${row.patient_id}`, tone: "critical", tag: "Critical", rank: 0, patient: row, dest: destination("alerts", "Open clinical alerts"),
        title: plural(row.critical_alerts, "critical alert"),
        detail: [isPrimary && firstCritical ? firstCritical.title : `${plural(row.open_alerts, "alert")} open`, row.overdue_tasks ? plural(row.overdue_tasks, "overdue task") : ""].filter(Boolean).join(" · "),
      });
    } else if (row.overdue_tasks) {
      const overdueTask = isPrimary ? (tasks.data?.tasks || []).find((task) => task.is_overdue && !["completed", "cancelled"].includes(task.status)) : undefined;
      attention.push({
        key: `overdue-${row.patient_id}`, tone: "warning", tag: "Overdue", rank: 1, patient: row, dest: destination("tasks", "Open tasks"),
        title: plural(row.overdue_tasks, "overdue task"),
        detail: overdueTask ? [overdueBy(overdueTask.due_at, now), overdueTask.title].filter(Boolean).join(" · ") : `${plural(row.open_alerts, "alert")} open`,
      });
    } else if (row.open_alerts) {
      attention.push({
        key: `alerts-${row.patient_id}`, tone: "warning", tag: "Check", rank: 2, patient: row, dest: destination("alerts", "Open clinical alerts"),
        title: plural(row.open_alerts, "alert") + " to check", detail: `${plural(row.pending_tasks, "task")} pending`,
      });
    }
  });
  if (primary && (summary?.pending_documents || 0) > 0) {
    const doc = (documents.data?.documents || []).find((item) => ["needs_confirmation", "pending", "needs_manual_entry"].includes(item.ocr_status));
    attention.push({
      key: "documents", tone: "info", tag: "Confirm", rank: 3, patient: primary, dest: destination("inbound", "Open inbound reports"),
      title: `${plural(summary?.pending_documents || 1, "report")} to confirm`,
      detail: doc ? `${doc.filename} · read automatically, check before use` : "A person must confirm the values",
    });
  }
  if (primary && pendingDraftCount) {
    attention.push({
      key: "drafts", tone: "info", tag: "Review", rank: 4, patient: primary,
      dest: (() => { const feature = DRAFT_FEATURES.find((_, i) => drafts[i].data?.drafts?.some((draft) => PENDING_DRAFT.has(draft.status))); const page = feature ? DRAFT_PAGE[feature] : undefined; return page ? destination(page.nav, page.label) : undefined; })(),
      title: `${plural(pendingDraftCount, "MediBytes Analysis")} awaiting review`, detail: "Not part of the record until a clinician approves it",
    });
  }
  attention.sort((a, b) => a.rank - b.rank || (b.patient?.critical_alerts ?? 0) - (a.patient?.critical_alerts ?? 0));

  // ---------- Patients by urgency ----------
  const urgency = (row: Row) => row.critical_alerts * 100 + row.open_alerts * 10 + row.overdue_tasks + (row.encounter_status === "discharged" ? -1000 : 0);
  const patients = [...rows].sort((a, b) => urgency(b) - urgency(a) || a.name.localeCompare(b.name)).filter((row) => !signOff || SIGN_OFF_MATCH[signOff](row));

  // UX-13/15/16: filter box, column filters and sorting on the rows already loaded (no new request).
  const attentionTable = useTable(attention, {
    search: (i) => `${i.patient?.name || ""} ${i.patient?.mrn || ""} ${i.title} ${i.detail}`,
    filters: [{ key: "type", label: "Type", get: (i) => i.tag }],
    sorts: { patient: (i) => i.patient?.name, ward: (i) => place(i.patient), type: (i) => i.rank, issue: (i) => i.title },
    needsFirst: (i) => i.rank,
  }, { patient: "Patient", ward: "Ward / Bed", type: "Type", issue: "Issue" });
  const queueTable = useTable(myWork.data?.tasks, {
    search: (t) => `${t.title} ${t.patient_name} ${t.assigned_to || ""}`,
    filters: [{ key: "status", label: "Status", get: (t) => (!t.assigned_to && !t.assignee_role ? "to assign" : t.status.replace(/_/g, " ")) }],
    sorts: { task: (t) => t.title, patient: (t) => t.patient_name, ward: (t) => place(t), given: (t) => t.assigned_to || t.assignee_role, due: (t) => t.due_at, status: (t) => t.status },
    needsFirst: (t) => (t.is_overdue ? 0 : 1),
  }, { task: "Task", patient: "Patient", ward: "Ward / Bed", given: "Given to", due: "Due", status: "Status" });
  const patientTable = useTable(patients, {
    search: (r) => `${r.name} ${r.mrn} ${place(r)}`,
    filters: [{ key: "status", label: "Status", get: (r) => patientStatus(r).text }, { key: "ward", label: "Ward", get: (r) => r.ward || null }],
    sorts: { mrn: (r) => r.mrn, name: (r) => r.name, ward: (r) => place(r), status: (r) => patientStatus(r).text, alerts: (r) => r.open_alerts, overdue: (r) => r.overdue_tasks },
    needsFirst: (r) => -urgency(r),
  }, { mrn: "MRN", name: "Name", ward: "Ward / Bed", status: "Status", alerts: "Alerts", overdue: "Overdue" });

  // ---------- Wards: occupied = active encounters; capacity = configured bed list ----------
  const occupied = summary?.wards || {};
  const wards = WARDS.map((ward) => ({ name: ward.name, used: occupied[ward.name] || 0, total: ward.beds.length }));
  const totalUsed = wards.reduce((sum, ward) => sum + ward.used, 0);
  const totalBeds = wards.reduce((sum, ward) => sum + ward.total, 0);
  const freeBeds = totalBeds - totalUsed;

  // ---------- KPIs, hospital-wide ----------
  const kpis = summary ? [
    { key: "patients", label: "Patients in care", value: summary.active_encounters, note: `${summary.patients} on record`, feature: true, to: "/patients" },
    { key: "critical", label: "Critical alerts", value: summary.critical_alerts, note: `${summary.open_alerts} alerts open`, tone: "critical" },
    { key: "overdue", label: "Overdue tasks", value: summary.overdue_tasks, note: `${summary.escalated_tasks} escalated`, tone: "warning" },
    { key: "beds", label: "Free beds", value: freeBeds, note: `of ${totalBeds} configured beds` },
  ] : [];

  // ---------- Pending work, hospital-wide (counts only) ----------
  const referralCount = (referrals.data?.referrals || []).filter((item) => ["sent", "acknowledged"].includes(item.status)).length;
  const requestCount = (requests.data?.requests || []).filter((item) => item.status === "approved").length;
  const pending = summary ? [
    { key: "notes", label: "MediBytes Analysis to review", value: pendingDraftCount, note: "Not yet approved", tone: "info" },
    { key: "documents", label: "Reports to confirm", value: summary.pending_documents, note: "OCR values need a person", tone: "info" },
    { key: "referrals", label: "Referrals awaiting reply", value: referralCount || summary.open_referrals, note: "Sent or acknowledged" },
    { key: "requests", label: "Investigations", value: requestCount || summary.pending_investigations, note: "Approved requests" },
    { key: "discharge", label: "Discharges to sign", value: summary.discharge_reviews, note: summary.draft_discharges ? `${summary.draft_discharges} drafts` : "Reviewed, unsigned" },
    { key: "meds", label: "Medicine differences", value: summary.medicine_discrepancies, note: "Home vs inpatient", tone: summary.medicine_discrepancies ? "warning" : undefined },
  ] : [];

  const detailsLoading = [alerts, tasks, documents].some((query) => query.isLoading);
  const counts: { key: string; label: string; value: number; note: string; tone?: string; to?: string }[] = [...kpis, ...pending];

  return (
    <div className="page his-dash">
      <header className="page-header">
        <div className="page-header-text">
          <h1 className="page-h1">{sentenceCase("Hospital Dashboard")}</h1>
          <p className="page-desc">What needs attention across the hospital today. Open a patient to act.</p>
        </div>
        <div className="page-header-actions button-row">
          {admin ? null : <Updated at={dashboard.dataUpdatedAt} onRefresh={() => void queryClient.invalidateQueries()} fetching={dashboard.isFetching} />}
          <Link className="btn" to="/patients">Patient list</Link>
          {admin ? (
            <>
              <Link className="btn" to="/credits">Credits</Link>
              <button type="button" className="btn" onClick={() => void queryClient.invalidateQueries()} disabled={overview.isFetching}>
                <Icon name="refresh" size={14} /> {overview.isFetching ? "Refreshing…" : "Refresh"}
              </button>
              {overview.data ? <span className="ins-asof">Data as of {asOf(overview.data.as_of)} · updated when you press Refresh</span> : null}
            </>
          ) : null}
        </div>
      </header>

      {dashboard.isError ? (
        <Banner tone="danger" role="alert" actions={<button className="btn btn-sm" onClick={() => dashboard.refetch()}>Try again</button>}>
          The hospital dashboard could not be loaded. {(dashboard.error as Error).message}
        </Banner>
      ) : null}

      {/* Revenue at risk sits on Billing: with demo bill data it is one patient's bill, not a hospital figure. */}
      {admin ? <RightNow overview={overview} hide={["revenue_at_risk"]} /> : null}

      {/* Senior doctor: what only a senior doctor can sign off, first. Counts come from the hospital dashboard; a tile filters the Patients table. */}
      {admin ? null : <section className="his-box" aria-labelledby="so-title">
        <h2 className="his-box-title" id="so-title">Waiting for my sign-off</h2>
        <p className="his-box-purpose">What only you can approve or sign. Approving and signing stay on their own buttons.</p>
        {summary ? (
          <>
            <div className="ins-tiles">
              <CountTile label={SIGN_OFF_LABEL.drafts} value={pendingDraftCount} onClick={() => setSignOff("drafts")}
                note={`${plural(rows.filter(SIGN_OFF_MATCH.drafts).length, "patient")} · only you approve`} />
              <CountTile label={SIGN_OFF_LABEL.discharges} value={summary.discharge_reviews} onClick={() => setSignOff("discharges")}
                note={`${plural(rows.filter(SIGN_OFF_MATCH.discharges).length, "patient")} · only you sign`} />
              <CountTile label={SIGN_OFF_LABEL.critical} value={summary.critical_alerts} onClick={() => setSignOff("critical")}
                note={`on ${plural(rows.filter(SIGN_OFF_MATCH.critical).length, "patient")} · only a senior doctor`} />
              <CountTile label={SIGN_OFF_LABEL.reports} value={summary.pending_documents} onClick={() => setSignOff("reports")}
                note="OCR values need a person" />
            </div>
            <p className="his-box-empty">Click a tile: the Patients table below shows the patients with that item. Counts come from the existing hospital dashboard API.</p>
          </>
        ) : dashboard.isError ? null : <Skeleton count={2} />}
      </section>}

      {/* The Admin dashboard has no Needs attention list (team lead, 15 Dec); other roles keep it. */}
      {admin ? null : <section className="his-box">
        <h2 className="his-box-title">Needs attention</h2>
        <p className="his-box-purpose">What to look at first, most urgent on top. Each button opens the page where you act.</p>
        {dashboard.isLoading || (data && detailsLoading && !attention.length) ? <Skeleton variant="rows" count={3} /> : attention.length ? (
          <>
          <TableToolbar table={attentionTable} label="items" />
          <table className="table sticky-head">
            <thead><tr><SortTh table={attentionTable} col="patient">Patient</SortTh><SortTh table={attentionTable} col="ward">Ward / Bed</SortTh><SortTh table={attentionTable} col="type">Type</SortTh><SortTh table={attentionTable} col="issue">Issue</SortTh><th>Detail</th><th /></tr></thead>
            <tbody>
              {attentionTable.shown.map((item) => {
                const action = openPatient(item.patient);
                // UX-03: the button says where it goes and opens the patient straight there; a role without that page keeps Open patient.
                const direct = item.dest && item.patient && openChartAvailable(item.patient) ? item.dest : undefined;
                return (
                  <tr key={item.key}>
                    <td>{item.patient?.name || "-"}</td>
                    <td>{place(item.patient) || "-"}</td>
                    <td><StatusLabel tone={item.tone}>{item.tag}</StatusLabel></td>
                    <td>{item.title}</td>
                    <td className="muted">{item.detail}</td>
                    <td className="right">
                      {direct ? <button type="button" className="btn btn-sm" onClick={() => openChart(item.patient!.patient_id, direct.to)}>{direct.label}</button>
                        : action?.onClick ? <button type="button" className="btn btn-sm" onClick={action.onClick}>{action.label}</button>
                        : action?.to ? <Link className="btn btn-sm" to={action.to}>{action.label}</Link> : null}
                      {item.patient && openChartAvailable(item.patient) ? <OpenOnMenu patientId={item.patient.patient_id} patientName={item.patient.name} /> : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </>
        ) : <p className="his-box-empty">Nothing needs attention right now. Alerts, reports to confirm and drafts to review appear here as they arrive; see <NextLink page="alerts">Clinical alerts</NextLink>.</p>}
        {attention.length ? <StatusKey tones={["critical", "warning", "info"]} /> : null}
      </section>}

      {/* Senior doctor: every open task across patients (the Senior manages all of them). Accept, assign and escalate stay on the Tasks page. */}
      {admin ? null : <section className="his-box">
        <h2 className="his-box-title">Task queue · all patients</h2>
        <p className="his-box-purpose">Every open task. Accepting, assigning and escalating are done on the Tasks page.</p>
        {myWork.isLoading ? <Skeleton variant="rows" count={3} /> : isPreviewGap(myWork.error) ? <PreviewNotice /> : myWork.isError ? (
          <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={() => void myWork.refetch()}>Try again</button>}>
            The task queue could not be loaded. {(myWork.error as Error).message}
          </Banner>
        ) : myWork.data?.tasks.length ? (
          <>
          <TableToolbar table={queueTable} label="tasks" />
          <table className="table sticky-head">
            <thead><tr><SortTh table={queueTable} col="task">Task</SortTh><SortTh table={queueTable} col="patient">Patient</SortTh><SortTh table={queueTable} col="ward">Ward / Bed</SortTh><SortTh table={queueTable} col="given">Given to</SortTh><SortTh table={queueTable} col="due">Due</SortTh><SortTh table={queueTable} col="status">Status</SortTh><th /></tr></thead>
            <tbody>
              {queueTable.shown.map((task) => {
                const due = dueLabel(task.due_at, myWork.data!.as_of);
                const unassigned = !task.assigned_to && !task.assignee_role;
                return (
                  <tr key={task.id}>
                    <td className="strong">{task.title}</td>
                    <td>{task.patient_name}</td>
                    <td>{place(task)}</td>
                    <td>{task.assigned_to || (task.assignee_role || "").replace(/_/g, " ") || "-"}</td>
                    <td className={due.overdue ? "strong his-tone-critical" : ""}>{due.text}</td>
                    <td className={unassigned ? "strong his-tone-info" : ""}>
                      {unassigned ? "To assign" : task.status.replace(/_/g, " ")}{task.escalation_level ? " · escalated" : ""}
                    </td>
                    <td className="right"><button type="button" className="btn btn-sm" onClick={() => openChart(task.patient_id, "/tasks")}>Open in Tasks</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </>
        ) : <p className="his-box-empty">No open tasks. Tasks are assigned on the <NextLink page="tasks">Tasks page</NextLink> or accepted from a ward round note.</p>}
      </section>}

      <div className="his-dash-cols">
        <section className="his-box">
          <h2 className="his-box-title">{admin ? "Pending work" : "Other queues"}</h2>
          {summary ? (
            <table className="table">
              <thead><tr><th>Item</th><th className="right">Count</th><th>Note</th></tr></thead>
              <tbody>
                {counts.filter((c) => (admin ? PENDING_WORK : OTHER_QUEUES).includes(c.key)).map((c) => (
                  <tr key={c.key}>
                    <td>{c.to ? <Link to={c.to}>{c.label}</Link> : c.label}</td>
                    <td className={`right strong ${c.tone && c.value ? `his-tone-${c.tone}` : ""}`}>{c.value}</td>
                    <td className="muted">{c.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Skeleton count={6} />}
        </section>

        <section className="his-box">
          <h2 className="his-box-title">Ward occupancy {data ? `(${totalUsed} of ${totalBeds} beds in use${admin ? "" : ` · ${freeBeds} free`})` : ""}</h2>
          {data ? (
            <table className="table">
              <thead><tr><th>Ward</th><th className="right">Occupied</th><th className="right">Total</th><th className="right">Free</th></tr></thead>
              <tbody>
                {wards.map((w) => (
                  <tr key={w.name}>
                    <td>{w.name}</td>
                    <td className="right">{w.used}</td>
                    <td className="right">{w.total}</td>
                    <td className={`right ${w.used >= w.total ? "his-tone-critical strong" : ""}`}>{w.total - w.used}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Skeleton count={4} />}
        </section>
      </div>

      {admin ? null : <section className="his-box">
        <h2 className="his-box-title">Patients</h2>
        <p className="his-box-purpose">Every patient on record, most urgent first. Search, filter by status or ward, or sort a column.</p>
        {signOff ? (
          <p className="his-box-empty">
            Filter: <strong>{SIGN_OFF_LABEL[signOff]}</strong>{" "}
            <button type="button" className="btn btn-sm" onClick={() => setSignOff(null)} aria-label={`Clear the filter ${SIGN_OFF_LABEL[signOff]}`}>Show all patients ✕</button>
          </p>
        ) : null}
        {dashboard.isLoading ? <Skeleton variant="rows" count={5} /> : patients.length ? (
          <>
          <TableToolbar table={patientTable} label="patients" />
          <table className="table sticky-head">
            <thead><tr><SortTh table={patientTable} col="mrn">MRN</SortTh><SortTh table={patientTable} col="name">Name</SortTh><SortTh table={patientTable} col="ward">Ward / Bed</SortTh><SortTh table={patientTable} col="status">Status</SortTh><SortTh table={patientTable} col="alerts" numeric>Alerts</SortTh><SortTh table={patientTable} col="overdue" numeric>Overdue</SortTh><th /></tr></thead>
            <tbody>
              {patientTable.shown.map((row) => {
                const status = patientStatus(row);
                const action = openPatient(row)!;
                return (
                  <tr key={row.patient_id}>
                    <td className="mono">{row.mrn}</td>
                    <td>{row.name}</td>
                    <td>{place(row) || "-"}</td>
                    <td><StatusLabel tone={status.tone}>{status.text}</StatusLabel></td>
                    <td className="right">{row.open_alerts}</td>
                    <td className="right">{row.overdue_tasks}</td>
                    <td className="right">
                      {action.onClick ? <button type="button" className="btn btn-sm" onClick={action.onClick}>{action.label}</button>
                        : <Link className="btn btn-sm" to={action.to!}>{action.label}</Link>}
                      {openChartAvailable(row) ? <OpenOnMenu patientId={row.patient_id} patientName={row.name} /> : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </>
        ) : <p className="his-box-empty">{signOff ? "No patients have this item." : "No patients on record."}</p>}
        {patients.length ? <StatusKey tones={["critical", "warning", "info", "success", "neutral"]} /> : null}
      </section>}

      {/* Alert quality is not on the Senior's dashboard: the Admin sees it under MediBytes Performance. */}
    </div>
  );
}
