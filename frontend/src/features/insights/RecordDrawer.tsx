import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { get } from "../../api";
import { useOpenChart } from "../../components/openChart";
import { Banner, DataTable, Drawer, EmptyState, Pill, Skeleton } from "../../components/ui";
import type { Column } from "../../components/ui";
import { dayLabel, inr, query, when } from "./state";
import type { InsightRecord, Period, RecordPage } from "./types";

type KindInfo = {
  title: string;
  what: string;
  detail: string;
  at: string;
  by?: string;
  to?: { label: string; path: string };
  /** Columns in the report's order; default: patient, ward/bed, what, detail, when, by. */
  cols?: string[];
  /** One line above the list. */
  note?: string;
};

// Column headings per record list; every list has the same record shape plus a few fields of its own.
export const KINDS: Record<string, KindInfo> = {
  in_care: { title: "Patients in care", what: "Stay", detail: "Day of stay", at: "Admitted", by: "Attending (as recorded)",
    cols: ["patient", "place", "visit", "by", "days_admitted", "at"] },
  critical_alerts: { title: "Open critical alerts", what: "Alert", detail: "Rule", at: "Opened", to: { label: "Open in Clinical alerts", path: "/safety?tab=alerts" },
    cols: ["alert", "patient", "place", "open_for"], note: "Read-only list, longest open first. Alerts are handled on the patient's Clinical alerts page." },
  overdue_tasks: { title: "Overdue tasks", what: "Task", detail: "Overdue", at: "Due", by: "Assignee", to: { label: "Open in Tasks", path: "/tasks" },
    cols: ["title", "patient", "by", "at", "overdue_by", "escalation"], note: "Longest overdue first. Tasks are handled on the patient's Tasks page." },
  analysis_to_review: { title: "MediBytes Analysis to review", what: "Note type", detail: "Status", at: "Created",
    cols: ["title", "patient", "review_status", "age"], note: "Not part of the record until a clinician approves it. Oldest first." },
  discharge_blockers: { title: "Discharge blockers", what: "Stay", detail: "What is holding it", at: "Admitted", to: { label: "Open Discharge", path: "/discharge" },
    cols: ["patient", "place", "readiness", "missing", "warnings"] },
  revenue_at_risk: { title: "Revenue at risk", what: "Gaps", detail: "Amount", at: "Admitted", to: { label: "Open in Revenue leakage", path: "/revenue?tab=leakage" },
    cols: ["patient", "place", "gap", "findings", "top_item"] },
  hmis: { title: "HMIS link", what: "Message", detail: "Last error", at: "Queued", cols: ["title", "hmis_status", "attempts", "detail", "at", "patient"] },
  admissions: { title: "Admissions", what: "Admission", detail: "Ward", at: "Admitted" },
  discharges: { title: "Discharges", what: "Discharge", detail: "Stay", at: "Discharged", cols: ["patient", "ward", "admitted", "at", "stay"] },
  registrations: { title: "New registrations", what: "Registration", detail: "Age / sex", at: "Registered" },
  notes_signed: { title: "Notes signed", what: "Note", detail: "Type", at: "Signed", by: "Signed by", cols: ["title", "patient", "detail", "at", "by"] },
  discharge_summaries: { title: "Discharge summaries signed", what: "Summary", detail: "Type", at: "Signed", by: "Signed by" },
  reports_received: { title: "Scan/lab reports received", what: "Report", detail: "Type", at: "Received", by: "Uploaded by" },
  alerts_raised: { title: "Alerts raised", what: "Alert", detail: "Rule", at: "Raised" },
  critical_alerts_raised: { title: "Critical alerts raised", what: "Alert", detail: "Rule", at: "Raised" },
  alerts_resolved: { title: "Alerts resolved", what: "Alert", detail: "Rule · time to resolve", at: "Resolved" },
  tasks_created: { title: "Tasks created", what: "Task", detail: "Priority", at: "Created", by: "Assignee" },
  tasks_completed: { title: "Tasks completed", what: "Task", detail: "On time?", at: "Completed", by: "Assignee" },
  escalations: { title: "Escalations", what: "Task", detail: "Reason", at: "Escalated", by: "Assignee" },
  drafts_generated: { title: "Notes generated", what: "Note type", detail: "Status", at: "Generated", by: "Edited / signed by" },
  drafts_approved_unchanged: { title: "Notes approved unchanged", what: "Note type", detail: "Status", at: "Generated", by: "Signed by" },
  drafts_edited: { title: "Notes edited before sign-off", what: "Note type", detail: "Status", at: "Generated", by: "Edited by" },
  drafts_rejected: { title: "Notes rejected", what: "Note type", detail: "Status", at: "Generated" },
  values_confirmed: { title: "Report values confirmed", what: "Report", detail: "Value", at: "Confirmed", by: "Confirmed by" },
  values_typed: { title: "Report values typed by hand", what: "Report", detail: "Value", at: "Typed", by: "Typed by" },
  values_corrected: { title: "Report values corrected", what: "Report", detail: "Read → corrected", at: "Corrected", by: "Corrected by" },
  alerts_dismissed: { title: "Alerts dismissed", what: "Alert", detail: "Rule", at: "Raised" },
  alerts_false_positive: { title: "Alerts dismissed as false positive", what: "Alert", detail: "Rule", at: "Raised" },
  contradictions: { title: "Allergy conflicts found", what: "Alert", detail: "Rule", at: "Raised" },
};
// Where each draft type is reviewed, for "Open to review".
export const REVIEW_PAGE: Record<string, string> = {
  F1: "/notes?tab=consult", F2: "/notes?tab=admission", F3: "/notes?tab=round", F4: "/notes?tab=progress",
  F7: "/notes?tab=icu", F11: "/notes?tab=referral", F6: "/safety?tab=meds", F9: "/discharge", F10: "/documents?tab=requisition",
};

// Chart metrics whose day records come from another list.
export const RECORDS_FOR: Record<string, string> = { on_time_rate: "tasks_completed", alert_resolution_hours: "alerts_resolved" };

// Billing pages name their patient in the address (Admin Billing has no fallback patient).
const withPatient = (path: string, id: string) => (path.startsWith("/revenue") ? `${path}&patient=${encodeURIComponent(id)}` : path);
const dash = (value: ReactNode) => (value === null || value === undefined || value === "" ? <span className="muted">—</span> : value);
const list = (items?: string[], tone = "") => (items?.length
  ? <ul className={`ins-cell-list ${tone}`}>{items.map((item) => <li key={item}>{item}</li>)}</ul>
  : <span className="muted">None</span>);

function readiness(r: InsightRecord) {
  if (r.ready) return <span className="ins-status is-green"><span aria-hidden="true">●</span> Ready</span>;
  if (r.missing?.length) return <span className="ins-status is-red"><span aria-hidden="true">■</span> Not ready</span>;
  return <span className="ins-status is-amber"><span aria-hidden="true">▲</span> Needs a reason</span>;
}

/** Every column a list can use; KindInfo.cols picks and orders them. */
function columnSet(info: KindInfo): Record<string, Column<InsightRecord>> {
  return {
    patient: {
      key: "patient", header: "Patient", sort: (r) => r.patient_name || "",
      cell: (r) => (r.patient_name ? <><div className="cell-strong">{r.patient_name}</div><div className="cell-sub">{r.mrn}</div></> : <span className="muted">—</span>),
    },
    place: { key: "place", header: "Ward / Bed", sort: (r) => r.ward || "", cell: (r) => dash([r.ward, r.bed].filter(Boolean).join(" · ")) },
    ward: { key: "ward", header: "Ward", sort: (r) => r.ward || "", cell: (r) => dash(r.ward) },
    visit: { key: "visit", header: "Visit type", cell: (r) => dash(r.visit) },
    title: { key: "title", header: info.what, cell: (r) => <span className="cell-strong">{r.title}</span> },
    alert: { key: "alert", header: "Alert", cell: (r) => <><div className="cell-strong">{r.title}</div><div className="cell-sub">{r.detail}</div></> },
    detail: { key: "detail", header: info.detail, cell: (r) => dash(r.detail) },
    at: { key: "at", header: info.at, sort: (r) => r.at || "", className: "nowrap", cell: (r) => dash(when(r.at)) },
    by: { key: "by", header: info.by || "By", cell: (r) => dash(r.by) },
    open_for: { key: "open_for", header: "Open for", className: "nowrap", cell: (r) => <strong>{dash(r.open_for)}</strong> },
    overdue_by: { key: "overdue_by", header: "Overdue by", className: "nowrap", cell: (r) => <strong className="his-tone-warning">{dash(r.overdue_by)}</strong> },
    escalation: { key: "escalation", header: "Escalation", sort: (r) => r.escalation_level ?? 0,
      cell: (r) => (r.escalation_level ? <Pill tone="warning">Level {r.escalation_level}</Pill> : <span className="muted">Not escalated</span>) },
    review_status: { key: "review_status", header: "Status", cell: (r) => <Pill tone={r.detail === "Model unavailable" ? "warning" : "info"}>{r.detail}</Pill> },
    age: { key: "age", header: "Age", className: "nowrap", cell: (r) => dash(r.age) },
    days_admitted: { key: "days_admitted", header: "Days admitted", align: "right", sort: (r) => r.days_admitted ?? 0, cell: (r) => dash(r.days_admitted) },
    readiness: { key: "readiness", header: "Status", cell: readiness },
    missing: { key: "missing", header: "Missing", cell: (r) => (r.ready ? <span className="muted">—</span> : list(r.missing, "is-red")) },
    warnings: { key: "warnings", header: "Warnings", cell: (r) => (r.ready ? <span className="muted">—</span> : list(r.warnings, "is-amber")) },
    gap: { key: "gap", header: "Gap", align: "right", sort: (r) => r.gap ?? 0, cell: (r) => <strong>{r.gap === undefined ? "—" : inr(r.gap)}</strong> },
    findings: { key: "findings", header: "Findings", align: "right", cell: (r) => dash(r.findings) },
    top_item: { key: "top_item", header: "Top missed item",
      cell: (r) => (r.top_item ? <>{r.top_item}{r.top_amount ? <div className="cell-sub">{inr(r.top_amount)}</div> : null}</> : <span className="muted">—</span>) },
    hmis_status: { key: "hmis_status", header: "Status", cell: (r) => <Pill tone={r.status === "Failed" ? "critical" : "warning"}>{r.status}</Pill> },
    attempts: { key: "attempts", header: "Attempts", align: "right", cell: (r) => dash(r.attempts) },
    admitted: { key: "admitted", header: "Admitted", className: "nowrap", cell: (r) => dash(when(r.admitted_at)) },
    stay: { key: "stay", header: "Stay", className: "nowrap", cell: (r) => dash(r.detail.replace(/^Stay /, "")) },
  };
}

/** The records behind a number: ward filter, Load more, and the way to each patient. */
export function RecordDrawer({ kind, period, ward: pageWard, visit, day, days, rule, wards, onClose, onDay, onTrend, demoBill, hideDetail }: {
  kind: string;
  period: Period;
  ward?: string;
  visit?: string;
  day?: string;
  /** The period's days, for ‹ › between days. */
  days?: string[];
  rule?: string;
  wards?: string[];
  onClose: () => void;
  onDay?: (day: string) => void;
  onTrend?: () => void;
  demoBill?: boolean;
  /** Leave out the Detail column (MediBytes Performance Safety: no rule names). */
  hideDetail?: boolean;
}) {
  const info = KINDS[kind] || { title: kind, what: "Record", detail: "Detail", at: "When" };
  const [ward, setWard] = useState(pageWard || "");
  const openChart = useOpenChart();
  const records = useInfiniteQuery({
    queryKey: ["insights-records", kind, period, ward, visit, day, rule],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => get<RecordPage>(`/insights/records${query({ kind, period, ward, visit, day, rule, offset: pageParam, limit: 25 })}`),
    getNextPageParam: (last) => last.next_offset ?? undefined,
  });
  const rows = records.data?.pages.flatMap((page) => page.records) || [];
  const total = records.data?.pages[0]?.total ?? 0;
  const summary = records.data?.pages[0]?.summary;

  const index = day && days ? days.indexOf(day) : -1;
  const before = index > 0 ? days![index - 1] : null;
  const after = index >= 0 && index < days!.length - 1 ? days![index + 1] : null;

  const actions = (r: InsightRecord) => {
    if (!r.patient_id) return <span className="muted">No patient</span>;
    if (!r.browsable) return <Link className="btn btn-sm" to={`/patients?patient=${encodeURIComponent(r.patient_id)}`}>View summary</Link>;
    return (
      <span className="button-row ins-row-actions">
        <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!)}>Open patient</button>
        {info.to ? <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!, withPatient(info.to!.path, r.patient_id!))}>{info.to.label}</button> : null}
        {r.feature && REVIEW_PAGE[r.feature] ? <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!, REVIEW_PAGE[r.feature!])}>Open to review</button> : null}
      </span>
    );
  };

  const set = columnSet(info);
  const keys = (info.cols || ["patient", "place", "title", "detail", "at", ...(info.by ? ["by"] : [])]).filter((key) => !hideDetail || key !== "detail");
  const columns: Column<InsightRecord>[] = [
    ...keys.map((key) => set[key]),
    { key: "open", header: "", align: "right" as const, className: "nowrap", cell: actions },
  ];

  const count = `${total} ${total === 1 ? "record" : "records"}${ward ? ` in ${ward}` : ""}`;
  return (
    <Drawer
      wide
      title={day ? `${info.title} · ${dayLabel(day)}` : info.title}
      sub={records.data ? (kind === "discharge_blockers" && summary ? `${summary.blocked} of ${summary.started} not ready${ward ? ` in ${ward}` : ""}` : count) : undefined}
      onClose={onClose}
      footer={(
        <div className="button-row ins-drawer-foot">
          {day && onDay ? (
            <>
              <button type="button" className="btn btn-sm" onClick={() => before && onDay(before)} disabled={!before} aria-label="Previous day">
                ‹ {before ? dayLabel(before) : "Previous day"}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => after && onDay(after)} disabled={!after} aria-label="Next day">
                {after ? dayLabel(after) : "Next day"} ›
              </button>
            </>
          ) : null}
          {onTrend ? <button type="button" className="btn btn-sm" onClick={onTrend}>See trend</button> : null}
          <button type="button" className="btn btn-sm btn-primary" onClick={onClose}>{day ? "Back to chart" : "Close"}</button>
        </div>
      )}
    >
      {demoBill || kind === "revenue_at_risk" ? (
        <Banner tone="warning">
          <strong>Demo bill data.</strong> These amounts compare documented care with the demonstration bill, not a hospital billing feed.
          {summary?.amount !== undefined ? ` ${inr(summary.amount)} across ${summary.stays} ${summary.stays === 1 ? "stay" : "stays"} · ${summary.findings} findings.` : ""}
        </Banner>
      ) : null}
      {kind === "discharge_blockers" && summary ? (
        <p className="ins-drawer-lead">
          <strong>{summary.blocked} of {summary.started}</strong> {summary.started === 1 ? "stay" : "stays"} with a discharge summary started {summary.blocked === 1 ? "is" : "are"} not ready.
          Missing items come from the existing readiness check; warnings need a written reason when the summary is signed.
        </p>
      ) : null}
      {kind === "hmis" && summary ? <HmisBox link={summary} /> : null}
      {info.note ? <p className="ins-drawer-lead">{info.note}</p> : null}
      <div className="ins-drawer-tools">
        <label className="ins-select">
          <span>Ward</span>
          <select value={ward} onChange={(e) => setWard(e.target.value)}>
            <option value="">All wards</option>
            {(wards || []).map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
        </label>
        <Pill tone="neutral">Read only</Pill>
      </div>
      {kind === "hmis" ? <h3 className="ins-drawer-h">Messages waiting or failed</h3> : null}
      {records.isLoading ? <Skeleton variant="rows" count={4} /> : records.isError ? (
        <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={() => void records.refetch()}>Try again</button>}>
          Could not load the records. {(records.error as Error).message}
        </Banner>
      ) : (
        <>
          <div className="ins-table-scroll">
            <DataTable columns={columns} rows={rows} rowKey={(r) => r.id} caption={info.title}
              empty={<EmptyState icon="inbox" title="No records">Nothing matches these filters.</EmptyState>} />
          </div>
          {records.hasNextPage ? (
            <div className="ins-more">
              <button type="button" className="btn btn-sm" onClick={() => void records.fetchNextPage()} disabled={records.isFetchingNextPage}>
                {records.isFetchingNextPage ? "Loading…" : `Load more (${rows.length} of ${total})`}
              </button>
            </div>
          ) : null}
        </>
      )}
      {kind === "hmis" ? <p className="ins-foot">There is no Retry button here: retrying a message needs the system-only ingest permission.</p> : null}
    </Drawer>
  );
}

/** HMIS link connection box: status, last sync and what it brought in. */
function HmisBox({ link }: { link: NonNullable<RecordPage["summary"]> }) {
  const failedSync = link.last_sync_status === "failed";
  const status = !link.configured ? "Not connected" : failedSync ? "Sync failed" : "Connected";
  const tone = !link.configured ? "no_data" : failedSync || link.failed ? "red" : link.queued || link.not_configured ? "amber" : "green";
  return (
    <div className={`ins-hmis is-${tone}`}>
      <dl>
        <div><dt>Connection</dt><dd><strong>{status}</strong>{link.host ? ` · ${link.host}` : ""}</dd></div>
        <div><dt>Last sync</dt><dd>{link.last_sync_at ? `${when(link.last_sync_at)} (${link.last_sync_ago})` : "Never"}{link.last_sync_status ? ` · ${link.last_sync_status}` : ""}</dd></div>
        <div><dt>Records created / skipped</dt><dd>{link.last_sync ? `${link.last_sync.created} / ${link.last_sync.skipped}${link.last_sync.errors ? ` · ${link.last_sync.errors} errors` : ""}` : "—"}</dd></div>
        <div><dt>Messages</dt><dd>{link.failed ?? 0} failed · {link.queued ?? 0} waiting · {link.not_configured ?? 0} held</dd></div>
      </dl>
      {link.banner ? <p className="ins-foot">{link.banner}</p> : null}
    </div>
  );
}
