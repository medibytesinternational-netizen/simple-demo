import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { get } from "../../api";
import { useOpenChart } from "../../components/openChart";
import { Banner, DataTable, Drawer, EmptyState, Pill, Skeleton } from "../../components/ui";
import type { Column } from "../../components/ui";
import { dayLabel, query, when } from "./state";
import type { InsightRecord, Period, RecordPage } from "./types";

type KindInfo = { title: string; what: string; detail: string; at: string; by?: string; to?: { label: string; path: string } };

// Column headings per record list; every list has the same record shape.
export const KINDS: Record<string, KindInfo> = {
  in_care: { title: "Patients in care", what: "Stay", detail: "Day of stay", at: "Admitted", by: "Attending (as recorded)" },
  critical_alerts: { title: "Open critical alerts", what: "Alert", detail: "Rule", at: "Opened", to: { label: "Open in Clinical alerts", path: "/safety?tab=alerts" } },
  overdue_tasks: { title: "Overdue tasks", what: "Task", detail: "Overdue", at: "Due", by: "Assignee", to: { label: "Open in Tasks", path: "/tasks" } },
  analysis_to_review: { title: "MediBytes Analysis to review", what: "Note type", detail: "Status", at: "Created", by: "Edited by" },
  discharge_blockers: { title: "Discharge blockers", what: "Stay", detail: "What is holding it", at: "Admitted", to: { label: "Open Discharge", path: "/discharge" } },
  revenue_at_risk: { title: "Revenue at risk", what: "Gaps", detail: "Amount", at: "Admitted", to: { label: "Open in Revenue leakage", path: "/revenue?tab=leakage" } },
  hmis: { title: "HMIS link: messages not sent", what: "Message", detail: "Last error", at: "Queued" },
  admissions: { title: "Admissions", what: "Admission", detail: "Ward", at: "Admitted" },
  discharges: { title: "Discharges", what: "Discharge", detail: "Length of stay", at: "Discharged" },
  registrations: { title: "New registrations", what: "Registration", detail: "Age / sex", at: "Registered" },
  notes_signed: { title: "Notes signed", what: "Note", detail: "Type", at: "Signed", by: "Signed by" },
  discharge_summaries: { title: "Discharge summaries signed", what: "Summary", detail: "Type", at: "Signed", by: "Signed by" },
  reports_received: { title: "Scan/lab reports received", what: "Report", detail: "Type", at: "Received", by: "Uploaded by" },
  alerts_raised: { title: "Alerts raised", what: "Alert", detail: "Rule", at: "Raised" },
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

/** The records behind a number: ward filter, Load more, and the way to each patient. */
export function RecordDrawer({ kind, period, ward: pageWard, visit, day, rule, wards, onClose, onDay, onTrend, demoBill }: {
  kind: string;
  period: Period;
  ward?: string;
  visit?: string;
  day?: string;
  rule?: string;
  wards?: string[];
  onClose: () => void;
  onDay?: (day: string) => void;
  onTrend?: () => void;
  demoBill?: boolean;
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

  const shift = (days: number) => {
    if (!day || !onDay) return;
    const next = new Date(`${day}T12:00:00Z`);
    next.setUTCDate(next.getUTCDate() + days);
    onDay(next.toISOString().slice(0, 10));
  };

  const actions = (r: InsightRecord) => {
    if (!r.patient_id) return <span className="muted">No patient</span>;
    if (!r.browsable) return <Link className="btn btn-sm" to={`/patients?patient=${encodeURIComponent(r.patient_id)}`}>View summary</Link>;
    return (
      <span className="button-row">
        <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!)}>Open patient</button>
        {info.to ? <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!, info.to!.path)}>{info.to.label}</button> : null}
        {r.feature && REVIEW_PAGE[r.feature] ? <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!, REVIEW_PAGE[r.feature!])}>Open to review</button> : null}
      </span>
    );
  };

  const columns: Column<InsightRecord>[] = [
    {
      key: "patient", header: "Patient", sort: (r) => r.patient_name || "",
      cell: (r) => (r.patient_name ? <><div className="cell-strong">{r.patient_name}</div><div className="cell-sub">{r.mrn}</div></> : <span className="muted">—</span>),
    },
    { key: "place", header: "Ward / Bed", sort: (r) => r.ward || "", cell: (r) => [r.ward, r.bed].filter(Boolean).join(" · ") || "—" },
    { key: "title", header: info.what, cell: (r) => r.title },
    { key: "detail", header: info.detail, cell: (r) => r.detail || "—" },
    { key: "at", header: info.at, sort: (r) => r.at || "", className: "nowrap", cell: (r) => when(r.at) || "—" },
    ...(info.by ? [{ key: "by", header: info.by, cell: (r: InsightRecord) => r.by || "—" }] : []),
    { key: "open", header: "", align: "right" as const, className: "nowrap", cell: actions },
  ];

  return (
    <Drawer
      wide
      title={day ? `${info.title} · ${dayLabel(day)}` : info.title}
      sub={records.data ? `${total} ${total === 1 ? "record" : "records"}${ward ? ` in ${ward}` : ""}` : undefined}
      onClose={onClose}
      footer={(
        <div className="button-row">
          {day && onDay ? (
            <>
              <button type="button" className="btn btn-sm" onClick={() => shift(-1)} aria-label="Previous day">‹ Previous day</button>
              <button type="button" className="btn btn-sm" onClick={() => shift(1)} aria-label="Next day">Next day ›</button>
            </>
          ) : null}
          {onTrend ? <button type="button" className="btn btn-sm" onClick={onTrend}>See trend</button> : null}
          <button type="button" className="btn btn-sm" onClick={onClose}>{day ? "Back to chart" : "Close"}</button>
        </div>
      )}
    >
      {demoBill ? <Banner tone="warning">Demo bill data: these amounts come from the demonstration bill, not a hospital billing feed.</Banner> : null}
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
      {records.isLoading ? <Skeleton variant="rows" count={4} /> : records.isError ? (
        <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={() => void records.refetch()}>Try again</button>}>
          Could not load the records. {(records.error as Error).message}
        </Banner>
      ) : (
        <>
          <DataTable columns={columns} rows={rows} rowKey={(r) => r.id} caption={info.title}
            empty={<EmptyState icon="inbox" title="No records">Nothing matches these filters.</EmptyState>} />
          {records.hasNextPage ? (
            <div className="ins-more">
              <button type="button" className="btn btn-sm" onClick={() => void records.fetchNextPage()} disabled={records.isFetchingNextPage}>
                {records.isFetchingNextPage ? "Loading…" : `Load more (${rows.length} of ${total})`}
              </button>
            </div>
          ) : null}
        </>
      )}
    </Drawer>
  );
}
