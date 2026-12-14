import { useQuery, useQueryClient } from "@tanstack/react-query";
import { get } from "../api";
import { PageHeader } from "../components/PageHeader";
import { WARDS } from "../components/wards";
import { KINDS, RECORDS_FOR, RecordDrawer } from "../features/insights/RecordDrawer";
import { TrendChart } from "../features/insights/TrendChart";
import { Basis, FilterBar, PeriodCard, SectionState } from "../features/insights/parts";
import { changeText, formatValue, query, useInsightParams } from "../features/insights/state";
import type { Comparison, Overview } from "../features/insights/types";

/** Hospital Activity: period cards, this period against the previous one, wards and beds. */
export function HospitalActivityPage() {
  const p = useInsightParams();
  const queryClient = useQueryClient();
  const filters = { period: p.period, ward: p.ward, visit: p.visit };
  const overview = useQuery<Overview>({ queryKey: ["insights-overview", filters], queryFn: () => get(`/insights/overview${query(filters)}`) });
  const comparison = useQuery<Comparison>({ queryKey: ["insights-comparison", filters], queryFn: () => get(`/insights/comparison${query(filters)}`) });
  const metrics = comparison.data?.metrics || [];
  const selected = metrics.find((m) => m.key === p.metric) || metrics.find((m) => m.key === "admissions") || metrics[0];
  const wards = overview.data?.filters.wards || [];
  const refreshing = overview.isFetching || comparison.isFetching;

  const occupancy = comparison.data?.occupancy || {};
  const beds = [
    ...WARDS.map((ward) => ({ name: ward.name, used: occupancy[ward.name] || 0, total: ward.beds.length as number | null })),
    ...Object.keys(occupancy).filter((name) => !WARDS.some((w) => w.name === name)).map((name) => ({ name, used: occupancy[name], total: null })),
  ];

  const recordKind = (key: string) => RECORDS_FOR[key] || key;
  const panelOpen = !!p.panel && !!KINDS[p.panel];

  return (
    <div className="page ins-page">
      <PageHeader title="Hospital Activity" description="What happened in the chosen period, compared with the period before it. Click any figure to see the records." />
      <FilterBar wards={wards} visits={overview.data?.filters.visits} asOfTime={comparison.data?.as_of || overview.data?.as_of}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-overview"] }).then(() => queryClient.invalidateQueries({ queryKey: ["insights-comparison"] }))}
        refreshing={refreshing} />

      <section className="his-box ins-section" aria-labelledby="ins-period">
        <h2 className="his-box-title" id="ins-period">This period</h2>
        <SectionState loading={overview.isLoading} error={overview.error} onRetry={() => void overview.refetch()}>
          <div className="ins-cards">
            {(overview.data?.cards || []).map((card) => <PeriodCard key={card.key} metric={card} onOpen={() => p.open(card.key)} />)}
          </div>
        </SectionState>
      </section>

      <section className="his-box ins-section" aria-labelledby="ins-compare" id="ins-compare-section">
        <h2 className="his-box-title" id="ins-compare">Performance comparison</h2>
        <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}>
          <div className="ins-compare">
            <table className="table ins-metrics">
              <caption className="sr-only">Metrics, this period against the previous period. Select a row to chart it.</caption>
              <thead><tr><th>Metric</th><th className="right">This period</th><th className="right">Previous</th><th>Change</th><th>Basis</th></tr></thead>
              <tbody>
                {metrics.map((m) => (
                  <tr key={m.key} className={selected?.key === m.key ? "is-selected" : ""} aria-selected={selected?.key === m.key}>
                    <td>
                      <button type="button" className="ins-link" onClick={() => p.update({ metric: m.key })}>{m.label}</button>
                    </td>
                    <td className="right strong">{formatValue(m.current, m.unit)}</td>
                    <td className="right">{formatValue(m.previous, m.unit)}</td>
                    <td className="muted">{m.current === null ? m.reason || "No data" : changeText(m)}</td>
                    <td><Basis basis={m.basis} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {selected ? (
              <div>
                <p className="chart-caption">
                  {selected.label}: {formatValue(selected.current, selected.unit)} against {formatValue(selected.previous, selected.unit)} · <Basis basis={selected.basis} />
                </p>
                {selected.current === null && selected.reason?.includes("no ward") ? (
                  <p className="chart-empty">{selected.reason}</p>
                ) : (
                  <TrendChart series={selected.series || []} unit={selected.unit} label={selected.label}
                    onDay={(day) => p.open(recordKind(selected.key), { day })} />
                )}
              </div>
            ) : null}
          </div>
        </SectionState>
      </section>

      <div className="his-dash-cols">
        <section className="his-box ins-section" aria-labelledby="ins-wards">
          <h2 className="his-box-title" id="ins-wards">Ward comparison</h2>
          <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}
            empty={!comparison.data?.wards.length} emptyText="No wards on record yet.">
            <table className="table">
              <caption className="sr-only">This period by ward. Select a ward to filter the page.</caption>
              <thead><tr><th>Ward</th><th className="right">In care now</th><th className="right">Admissions</th><th className="right">Discharges</th><th className="right">Notes signed</th><th className="right">Alerts raised</th><th className="right">Tasks completed</th></tr></thead>
              <tbody>
                {(comparison.data?.wards || []).map((row) => (
                  <tr key={row.ward} className={p.ward === row.ward ? "is-selected" : ""}>
                    <td><button type="button" className="ins-link" onClick={() => p.update({ ward: row.ward })} aria-label={`Filter the page to ${row.ward}`}>{row.ward}</button></td>
                    <td className="right">{row.in_care}</td>
                    <td className="right">{row.admissions}</td>
                    <td className="right">{row.discharges}</td>
                    <td className="right">{row.notes_signed}</td>
                    <td className="right">{row.alerts_raised}</td>
                    <td className="right">{row.tasks_completed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </SectionState>
        </section>

        <section className="his-box ins-section" aria-labelledby="ins-beds">
          <h2 className="his-box-title" id="ins-beds">Bed occupancy by ward</h2>
          <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}>
            <table className="table">
              <thead><tr><th>Ward</th><th className="right">Occupied</th><th className="right">Beds</th><th className="right">Free</th></tr></thead>
              <tbody>
                {beds.map((w) => (
                  <tr key={w.name}>
                    <td>{w.name}</td>
                    <td className="right">{w.used}</td>
                    <td className="right">{w.total ?? "—"}</td>
                    <td className={`right ${w.total !== null && w.used >= w.total ? "his-tone-critical strong" : ""}`}>{w.total === null ? "—" : w.total - w.used}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="ins-foot">Occupied: stays in care now (Measured). Beds: the configured bed list.</p>
          </SectionState>
        </section>
      </div>

      {panelOpen ? (
        <RecordDrawer
          kind={p.panel} period={p.period} ward={p.ward} visit={p.visit} day={p.day || undefined} wards={wards}
          onClose={p.close}
          onDay={p.day ? (day) => p.update({ day }) : undefined}
          onTrend={!p.day && metrics.some((m) => m.key === p.panel) ? () => {
            p.update({ panel: null, metric: p.panel });
            document.getElementById("ins-compare-section")?.scrollIntoView({ behavior: "smooth" });
          } : undefined}
        />
      ) : null}
    </div>
  );
}
