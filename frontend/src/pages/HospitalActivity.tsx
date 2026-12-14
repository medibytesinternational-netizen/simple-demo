import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { KeyboardEvent } from "react";
import { get } from "../api";
import { PageHeader } from "../components/PageHeader";
import { WARDS } from "../components/wards";
import { KINDS, RECORDS_FOR, RecordDrawer } from "../features/insights/RecordDrawer";
import { TrendChart } from "../features/insights/TrendChart";
import { Basis, FilterBar, PeriodCard, SectionState } from "../features/insights/parts";
import { NO_COMPARISON, changeText, changeTone, formatValue, query, useInsightParams } from "../features/insights/state";
import type { Comparison, MetricSummary, Overview } from "../features/insights/types";

// The report's four period cards first, then the other period figures.
const CARD_ORDER = ["admissions", "discharges", "registrations", "notes_signed", "in_care", "discharge_summaries", "reports_received"];

/** Hospital Activity (Features 1 and 2): period cards, this period against the previous one, wards and beds. */
export function HospitalActivityPage() {
  const p = useInsightParams(true);
  const queryClient = useQueryClient();
  const filters = { period: p.period, ward: p.ward, visit: p.visit };
  const overview = useQuery<Overview>({ queryKey: ["insights-overview", filters], queryFn: () => get(`/insights/overview${query(filters)}`) });
  const comparison = useQuery<Comparison>({ queryKey: ["insights-comparison", filters], queryFn: () => get(`/insights/comparison${query(filters)}`) });
  const metrics = comparison.data?.metrics || [];
  const selected = metrics.find((m) => m.key === p.metric) || metrics.find((m) => m.key === "admissions") || metrics[0];
  const wards = overview.data?.filters.wards || [];
  const refreshing = overview.isFetching || comparison.isFetching;
  const compare = p.period !== "all";
  const cards = [...(overview.data?.cards || [])].sort((a, b) => CARD_ORDER.indexOf(a.key) - CARD_ORDER.indexOf(b.key));

  const occupancy = comparison.data?.occupancy || {};
  const beds = [
    ...WARDS.map((ward) => ({ name: ward.name, used: occupancy[ward.name] || 0, total: ward.beds.length as number | null })),
    ...Object.keys(occupancy).filter((name) => !WARDS.some((w) => w.name === name)).map((name) => ({ name, used: occupancy[name], total: null })),
  ];

  const recordKind = (key: string) => RECORDS_FOR[key] || key;
  const panelOpen = !!p.panel && !!KINDS[p.panel];
  const select = (m: MetricSummary) => p.update({ metric: m.key });
  // ↑ ↓ move the selected metric row, as the report describes.
  const onRowKey = (event: KeyboardEvent, index: number) => {
    const next = event.key === "ArrowDown" ? index + 1 : event.key === "ArrowUp" ? index - 1 : -1;
    if (next < 0 || next >= metrics.length) return;
    event.preventDefault();
    select(metrics[next]);
    (document.querySelectorAll<HTMLElement>(".ins-metrics tbody tr")[next])?.focus();
  };
  const scrollToChart = () => document.getElementById("ins-compare-section")?.scrollIntoView({ behavior: "smooth" });

  return (
    <div className="page ins-page">
      <PageHeader title="Hospital Activity" description="What happened in the chosen period, compared with the period before it. Click any figure, chart day or ward to see what is behind it." />
      <FilterBar wards={wards} visits={overview.data?.filters.visits} asOfTime={comparison.data?.as_of || overview.data?.as_of} allTime
        window={comparison.data?.window || overview.data?.window}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-overview"] }).then(() => queryClient.invalidateQueries({ queryKey: ["insights-comparison"] }))}
        refreshing={refreshing} />

      <section className="his-box ins-section" aria-labelledby="ins-period">
        <h2 className="his-box-title" id="ins-period">Hospital activity · {compare ? "this period against the previous one" : "all time"}</h2>
        <SectionState loading={overview.isLoading} error={overview.error} onRetry={() => void overview.refetch()}>
          <div className="ins-cards">
            {cards.map((card) => <PeriodCard key={card.key} metric={card} onOpen={() => p.open(card.key)} />)}
          </div>
        </SectionState>
      </section>

      <section className="his-box ins-section" aria-labelledby="ins-compare" id="ins-compare-section">
        <h2 className="his-box-title" id="ins-compare">Performance comparison</h2>
        <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}>
          <div className="ins-compare">
            <div className="ins-table-scroll">
              <table className="table ins-metrics">
                <caption className="sr-only">Metrics, this period against the previous period. Select a row, or use the up and down arrow keys, to chart it.</caption>
                <thead><tr><th>Metric</th><th className="right">This period</th>{compare ? <><th className="right">Previous</th><th>Change</th></> : null}</tr></thead>
                <tbody>
                  {metrics.map((m, i) => {
                    const active = selected?.key === m.key;
                    return (
                      <tr key={m.key} className={active ? "is-selected" : ""} aria-selected={active} tabIndex={active ? 0 : -1}
                        onClick={() => select(m)} onKeyDown={(e) => onRowKey(e, i)}>
                        <td>
                          <button type="button" className="ins-link" onClick={() => select(m)} onKeyDown={(e) => onRowKey(e, i)}>{m.label}</button>
                          {m.basis === "derived" ? <> <Basis basis="derived" /></> : null}
                        </td>
                        <td className="right strong">{m.not_ward_specific ? "—" : formatValue(m.current, m.unit)}</td>
                        {compare ? (
                          <>
                            <td className="right">{formatValue(m.previous, m.unit)}</td>
                            <td className={`ins-change is-${changeTone(m)}`}>
                              {m.not_ward_specific ? "— not ward-specific" : m.current === null ? m.reason || "No data" : changeText(m)}
                            </td>
                          </>
                        ) : null}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {!compare ? <p className="ins-foot">{NO_COMPARISON}: there is no earlier period.</p> : null}
            </div>
            {selected ? (
              selected.not_ward_specific ? (
                <p className="chart-empty">{selected.label} has no ward or visit type, so it cannot be shown for {p.ward || "this filter"}.</p>
              ) : (
                <TrendChart metric={selected} window={comparison.data?.window}
                  onDay={(day) => p.open(recordKind(selected.key), { day })} />
              )
            ) : null}
          </div>
        </SectionState>
      </section>

      <div className="his-dash-cols">
        <section className="his-box ins-section" aria-labelledby="ins-wards">
          <h2 className="his-box-title" id="ins-wards">Ward comparison</h2>
          <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}
            empty={!comparison.data?.wards.length} emptyText="No wards on record yet.">
            <div className="ins-table-scroll">
              <table className="table">
                <caption className="sr-only">This period by ward. Select a ward to filter the page.</caption>
                <thead><tr><th>Ward</th><th className="right">Admissions</th><th className="right">Discharges</th><th className="right">Critical alerts raised</th><th className="right">Tasks on time</th><th /></tr></thead>
                <tbody>
                  {(comparison.data?.wards || []).map((row) => (
                    <tr key={row.ward} className={p.ward === row.ward ? "is-selected" : ""}>
                      <td className="strong">{row.ward}</td>
                      <td className="right">{row.admissions}</td>
                      <td className="right">{row.discharges}</td>
                      <td className={`right ${row.critical_alerts_raised ? "his-tone-critical strong" : ""}`}>{row.critical_alerts_raised}</td>
                      <td className="right">{formatValue(row.on_time_rate, "%")}</td>
                      <td className="right">
                        <button type="button" className="btn btn-ghost btn-sm" onClick={() => p.update({ ward: p.ward === row.ward ? null : row.ward })}
                          aria-label={p.ward === row.ward ? `Remove the ${row.ward} filter` : `Filter the page to ${row.ward}`}>
                          {p.ward === row.ward ? "Clear ×" : "Filter ›"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="ins-foot">Filter › shows that ward only in the cards, table and chart (a Ward chip appears in the toolbar). Tasks on time is Derived: completed by the due time ÷ completed with a due time; "—" when none had one.</p>
          </SectionState>
        </section>

        <section className="his-box ins-section" aria-labelledby="ins-beds">
          <h2 className="his-box-title" id="ins-beds">Bed occupancy by ward</h2>
          <SectionState loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()}>
            <div className="ins-table-scroll">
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
            </div>
            <p className="ins-foot">Occupied: stays in care now (Measured). Beds: the configured bed list.</p>
          </SectionState>
        </section>
      </div>

      {panelOpen ? (
        <RecordDrawer
          kind={p.panel} period={p.period} ward={p.ward} visit={p.visit} day={p.day || undefined} wards={wards}
          days={comparison.data?.window.days}
          onClose={p.close}
          onDay={p.day ? (day) => p.update({ day }) : undefined}
          onTrend={!p.day && metrics.some((m) => m.key === p.panel) ? () => {
            p.update({ panel: null, metric: p.panel });
            scrollToChart();
          } : undefined}
        />
      ) : null}
    </div>
  );
}
