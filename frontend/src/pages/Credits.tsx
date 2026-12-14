import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, post } from "../api";
import { PageHeader } from "../components/PageHeader";
import { Banner, DataTable } from "../components/ui";
import type { Column } from "../components/ui";
import { useCan } from "../session";
import { TrendChart } from "../features/insights/TrendChart";
import { Basis, FilterBar, SectionState } from "../features/insights/parts";
import { changeText, formatValue, query, useInsightParams, when } from "../features/insights/state";
import { formatHospitalDate } from "../dates";
import type { CreditUsage } from "../features/insights/types";

type HistoryRow = CreditUsage["history"][number];

/** Credits & Usage: balance, what used credits in the period, by day, and buying a pack. */
export function CreditsPage() {
  const p = useInsightParams();
  const queryClient = useQueryClient();
  const canBuy = useCan("buy_credits");
  const [confirm, setConfirm] = useState<number | null>(null);
  const usage = useQuery<CreditUsage>({ queryKey: ["insights-credits", p.period], queryFn: () => get(`/insights/credits${query({ period: p.period })}`) });
  const buy = useMutation({
    mutationFn: (size: number) => post("/credits/packs", { size }),
    onSuccess: () => {
      setConfirm(null);
      void queryClient.invalidateQueries({ queryKey: ["insights-credits"] });
      void queryClient.invalidateQueries({ queryKey: ["credits"] });
    },
  });
  const data = usage.data;

  const history: Column<HistoryRow>[] = [
    { key: "at", header: "When", sort: (r) => r.at, className: "nowrap", cell: (r) => when(r.at) },
    { key: "operation", header: "Operation", sort: (r) => r.operation, cell: (r) => r.operation },
    { key: "feature", header: "Feature", cell: (r) => r.feature || "—" },
    { key: "patient", header: "Patient", cell: (r) => r.patient_name || "—" },
    { key: "by", header: "By", cell: (r) => r.by || "—" },
    { key: "credits", header: "Credits", align: "right", sort: (r) => r.credits, cell: (r) => r.credits },
    { key: "balance", header: "Balance after", align: "right", cell: (r) => r.balance_after.toLocaleString("en-IN") },
  ];

  return (
    <div className="page ins-page">
      <PageHeader title="Credits & Usage" description="MediBytes credits left, what used them in the chosen period, and adding a pack." />
      <FilterBar periodOnly asOfTime={data?.as_of} refreshing={usage.isFetching}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-credits"] })} />

      <section className="his-box ins-section">
        <h2 className="his-box-title">Balance</h2>
        <SectionState loading={usage.isLoading} error={usage.error} onRetry={() => void usage.refetch()}>
          {data ? (
            <>
              <div className="ins-cards">
                <div className="ins-stat"><span className="ins-tile-label">Credits left</span><span className="ins-tile-value">{data.balance.toLocaleString("en-IN")}</span>
                  <span className="ins-tile-note">of {data.pack_size.toLocaleString("en-IN")} in all packs</span></div>
                <div className="ins-stat"><span className="ins-card-head"><span className="ins-tile-label">Used this period</span><Basis basis="measured" /></span>
                  <span className="ins-tile-value">{data.used.toLocaleString("en-IN")}</span>
                  <span className="ins-change">{changeText({ ...data, current: data.used, unit: "" })}</span></div>
                <div className="ins-stat"><span className="ins-tile-label">Used since the last reset</span><span className="ins-tile-value">{data.used_total.toLocaleString("en-IN")}</span>
                  <span className="ins-tile-note">{data.history_since ? `history from ${formatHospitalDate(data.history_since)}` : "no usage recorded yet"}</span></div>
                <div className="ins-stat"><span className="ins-tile-label">Bought</span><span className="ins-tile-value">{data.bought_total.toLocaleString("en-IN")}</span>
                  <span className="ins-tile-note">added packs, beyond the starting pack</span></div>
              </div>
              {canBuy ? (
                <div className="ins-buy">
                  <span className="ins-tile-label">Buy credits</span>
                  {data.packs.map((size) => (
                    <button key={size} type="button" className="btn btn-sm" onClick={() => setConfirm(size)} disabled={buy.isPending}>
                      Add {size.toLocaleString("en-IN")}
                    </button>
                  ))}
                </div>
              ) : null}
              {confirm ? (
                <Banner tone="info" role="status" actions={(
                  <>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => buy.mutate(confirm)} disabled={buy.isPending}>
                      {buy.isPending ? "Adding…" : `Add ${confirm.toLocaleString("en-IN")} credits`}
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => setConfirm(null)}>Cancel</button>
                  </>
                )}>
                  Add a pack of {confirm.toLocaleString("en-IN")} credits to the hospital balance?
                </Banner>
              ) : null}
              {buy.isError ? <Banner tone="danger" role="alert">Could not add the pack. {(buy.error as Error).message}</Banner> : null}
            </>
          ) : null}
        </SectionState>
      </section>

      <div className="his-dash-cols">
        <section className="his-box ins-section">
          <h2 className="his-box-title">Used per operation</h2>
          <SectionState loading={usage.isLoading} error={usage.error} onRetry={() => void usage.refetch()}
            empty={!data?.by_operation.length} emptyText="No credits used in this period.">
            <table className="table">
              <thead><tr><th>Operation</th><th>Feature</th><th className="right">Times</th><th className="right">Credits</th></tr></thead>
              <tbody>
                {data?.by_operation.map((row) => (
                  <tr key={row.operation}><td>{row.label}</td><td>{row.feature_label || "—"}</td><td className="right">{row.count}</td><td className="right strong">{row.credits}</td></tr>
                ))}
              </tbody>
            </table>
          </SectionState>
        </section>
        <section className="his-box ins-section">
          <h2 className="his-box-title">Credits per operation</h2>
          <SectionState loading={usage.isLoading} error={usage.error} onRetry={() => void usage.refetch()}>
            <table className="table">
              <thead><tr><th>Operation</th><th className="right">Credits each</th></tr></thead>
              <tbody>{data?.schedule.map((row) => <tr key={row.operation}><td>{row.label}</td><td className="right">{row.credits}</td></tr>)}</tbody>
            </table>
            <ul className="ins-notes">{data?.notes.map((note) => <li key={note}>{note}</li>)}</ul>
          </SectionState>
        </section>
      </div>

      <section className="his-box ins-section">
        <h2 className="his-box-title">Daily usage</h2>
        <SectionState loading={usage.isLoading} error={usage.error} onRetry={() => void usage.refetch()}>
          {data ? (
            <TrendChart window={data.window} metric={{
              key: "credits", label: "Credits used", basis: "measured", unit: "", noun: "credits", better: "",
              current: data.used, previous: data.used_previous, change: data.change, change_pct: data.change_pct,
              no_previous: data.no_previous, series: data.series,
            }} />
          ) : null}
          {data ? <p className="ins-foot">Total {formatValue(data.used)} credits this period against {formatValue(data.used_previous)} the period before.</p> : null}
        </SectionState>
      </section>

      <section className="his-box ins-section">
        <h2 className="his-box-title">History</h2>
        <SectionState loading={usage.isLoading} error={usage.error} onRetry={() => void usage.refetch()}
          empty={!data?.history.length} emptyText="No credits used in this period.">
          <DataTable columns={history} rows={data?.history || []} rowKey={(r) => r.id} pageSize={20} caption="Credit history" />
        </SectionState>
      </section>
    </div>
  );
}
