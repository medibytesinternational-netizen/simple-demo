import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api";
import { PageHeader } from "../components/PageHeader";
import { AdminAccounts } from "../components/AccountSecurity";
import { useCan } from "../session";
import { useOpenChart } from "../components/openChart";
import { DataTable, Drawer, EmptyState, Skeleton, Banner } from "../components/ui";
import type { Column } from "../components/ui";
import { FilterBar, SectionState } from "../features/insights/parts";
import { REVIEW_PAGE } from "../features/insights/RecordDrawer";
import { query, useInsightParams, when } from "../features/insights/state";
import type { Doctors, InsightRecord, StaffRow } from "../features/insights/types";

/** Doctors & Staff: workload only (patients, open tasks, notes waiting, notes signed). No quality scores or ranking.
 * No period filter: the list is "now"; notes signed use the default window, named in the profile. */
const PERIOD = "7d";
const PERIOD_LABEL = "last 7 days";
export function StaffPage() {
  const p = useInsightParams();
  const canManageAccounts = useCan("manage_accounts");
  const queryClient = useQueryClient();
  const list = useQuery<Doctors>({ queryKey: ["insights-doctors", PERIOD], queryFn: () => get(`/insights/doctors${query({ period: PERIOD })}`) });

  const columns: Column<StaffRow>[] = [
    { key: "name", header: "Name", sort: (r) => r.name, cell: (r) => <button type="button" className="ins-link cell-strong" onClick={(e) => { e.stopPropagation(); p.update({ person: r.id }, true); }}>{r.name}</button> },
    { key: "role", header: "Role", sort: (r) => r.role_label, cell: (r) => r.role_label },
    { key: "patients", header: "Current patients", align: "right", sort: (r) => r.current_patients, cell: (r) => r.current_patients },
    { key: "tasks", header: "Open tasks", align: "right", sort: (r) => r.open_tasks, cell: (r) => r.open_tasks },
    { key: "open", header: "", align: "right", cell: (r) => <button type="button" className="btn btn-sm" onClick={(e) => { e.stopPropagation(); p.update({ person: r.id }, true); }}>View profile</button> },
  ];

  return (
    <div className="page ins-page">
      <PageHeader title="Doctors & Staff" description="Who is working with which patients, and what is waiting for them. Workload only: no quality scores or rankings." />
      <FilterBar periodOnly noPeriod asOfTime={list.data?.as_of} refreshing={list.isFetching}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-doctors"] })} />
      <section className="his-box ins-section">
        <h2 className="his-box-title">Doctors and nurses</h2>
        <SectionState loading={list.isLoading} error={list.error} onRetry={() => void list.refetch()} empty={!list.data?.staff.length} emptyText="No doctors or nurses on record.">
          <DataTable columns={columns} rows={list.data?.staff || []} rowKey={(r) => r.id} caption="Doctors and nurses"
            onRowClick={(r) => p.update({ person: r.id }, true)} />
          <p className="ins-foot">Current patients: {list.data?.link_note}, counted for patients in care now.</p>
        </SectionState>
      </section>
      {canManageAccounts ? <AdminAccounts /> : null}
      {p.person ? <PersonDrawer id={p.person} onClose={() => p.update({ person: null })} /> : null}
    </div>
  );
}

function PersonDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const openChart = useOpenChart();
  const detail = useQuery<Doctors>({
    queryKey: ["insights-doctors", PERIOD, id],
    queryFn: () => get(`/insights/doctors${query({ period: PERIOD, user_id: id })}`),
  });
  const person = detail.data?.person;
  const row = detail.data?.staff.find((s) => s.id === id);

  const open = (r: InsightRecord) => (!r.patient_id ? null : r.browsable
    ? (
      <span className="button-row">
        <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!)}>Open patient</button>
        {r.feature && REVIEW_PAGE[r.feature] ? <button type="button" className="btn btn-sm" onClick={() => openChart(r.patient_id!, REVIEW_PAGE[r.feature!])}>Open to review</button> : null}
      </span>
    )
    : <Link className="btn btn-sm" to={`/patients?patient=${encodeURIComponent(r.patient_id)}`}>View summary</Link>);
  const cols = (what: string, detail: string, at?: string): Column<InsightRecord>[] => [
    { key: "patient", header: "Patient", cell: (r) => <><div className="cell-strong">{r.patient_name || "—"}</div><div className="cell-sub">{r.mrn}</div></> },
    { key: "place", header: "Ward / Bed", cell: (r) => [r.ward, r.bed].filter(Boolean).join(" · ") || "—" },
    { key: "title", header: what, cell: (r) => r.title },
    ...(detail ? [{ key: "detail", header: detail, cell: (r: InsightRecord) => r.detail || "—" }] : []),
    ...(at ? [{ key: "at", header: at, className: "nowrap", cell: (r: InsightRecord) => when(r.at) || "—" }] : []),
    { key: "open", header: "", align: "right" as const, cell: (r) => open(r) },
  ];
  const block = (title: string, rows: InsightRecord[], columns: Column<InsightRecord>[], empty: string) => (
    <section className="ins-drawer-block">
      <h3 className="ins-drawer-h">{title} ({rows.length})</h3>
      {rows.length ? <DataTable columns={columns} rows={rows} rowKey={(r) => r.id} caption={title} />
        : <EmptyState icon="inbox" title={empty} />}
    </section>
  );

  return (
    <Drawer wide title={person?.name || "Profile"} sub={person ? `${person.role_label} · profile` : undefined} onClose={onClose}>
      {detail.isLoading ? <Skeleton variant="rows" count={4} /> : detail.isError ? (
        <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={() => void detail.refetch()}>Try again</button>}>
          Could not load this workload. {(detail.error as Error).message}
        </Banner>
      ) : person ? (
        <>
          <dl className="kv">
            <dt>Name</dt><dd>{person.name}</dd>
            <dt>Role</dt><dd>{person.role_label}</dd>
            <dt>Current patients</dt><dd>{row?.current_patients ?? person.patients.length}</dd>
            <dt>Open tasks</dt><dd>{row?.open_tasks ?? person.open_tasks.length}</dd>
          </dl>
          {block("Current patients", person.patients, cols("Linked by", ""), "No patients linked through tasks or notes")}
          {block("Open tasks", person.open_tasks, cols("Task", "Priority", "Due"), "No open tasks")}
          {block("Notes waiting for their approval", person.awaiting_approval, cols("Note type", "Status", "Generated"), "Nothing waiting for their sign-off")}
          {block(`Notes signed (${PERIOD_LABEL})`, person.notes_signed, cols("Note", "Type", "Signed"), "No notes signed in this period")}
        </>
      ) : null}
    </Drawer>
  );
}
