import type { ReactNode } from "react";
import { Icon } from "../../components/icons";
import { Banner, Skeleton } from "../../components/ui";
import { WARDS } from "../../components/wards";
import { NO_COMPARISON, PERIODS, asOf, changeText, changeTone, formatValue, useInsightParams, windowText } from "./state";
import type { Health, HealthStatus, InsightWindow, MetricSummary, Tile } from "./types";

export const STATUS: Record<HealthStatus, { word: string; shape: string }> = {
  green: { word: "Green", shape: "●" },
  amber: { word: "Amber", shape: "▲" },
  red: { word: "Red", shape: "■" },
  not_set: { word: "Target not set", shape: "○" },
  no_data: { word: "No data", shape: "—" },
};

/** Status as shape + word, never colour alone. */
export function StatusBadge({ status }: { status: HealthStatus }) {
  const s = STATUS[status];
  return <span className={`ins-status is-${status}`}><span aria-hidden="true">{s.shape}</span> {s.word}</span>;
}

/** Patients in care: every ward, the configured ones included when empty. */
function wardCounts(breakdown: Record<string, number>) {
  const names = [...WARDS.map((w) => w.name), ...Object.keys(breakdown).filter((n) => !WARDS.some((w) => w.name === n))];
  return names.map((name) => [name, breakdown[name] || 0] as const);
}

/** Right-now number with its workflow-health status as colour + shape + word. Opens its records. */
export function StatusTile({ tile, onOpen }: { tile: Tile; onOpen: () => void }) {
  const status = tile.status ? STATUS[tile.status] : null;
  const shown = tile.display || (tile.value === null ? "—" : formatValue(tile.value, tile.unit));
  const tall = !!tile.breakdown;
  return (
    <button type="button" className={`ins-tile${tile.status ? ` is-${tile.status}` : " is-plain"}${tall ? " is-tall" : ""}`} onClick={onOpen}
      aria-label={`${tile.label}: ${shown}${status ? `, ${status.word}` : ""}. Show the records.`}>
      <span className="ins-card-head">
        <span className="ins-tile-label">{tile.label}</span>
        {tile.basis ? <Basis basis={tile.basis} /> : null}
      </span>
      <span className={`ins-tile-value${tile.display ? " is-word" : ""}`}>{shown}</span>
      {tile.label_note ? <span className="ins-flag">{tile.label_note}</span> : null}
      {tile.value === null && tile.reason ? <span className="ins-tile-note">{tile.reason}</span>
        : tile.note ? <span className="ins-tile-note">{tile.note}</span> : null}
      {tall ? (
        <span className="ins-wards">
          {wardCounts(tile.breakdown!).map(([ward, n]) => (
            <span key={ward} className={n ? "" : "is-empty"}><span>{ward}</span><strong>{n}</strong></span>
          ))}
        </span>
      ) : null}
      {tile.status ? <StatusBadge status={tile.status} /> : null}
    </button>
  );
}

/** "Hospital workflow health" headline, the provisional-targets note and the in-place "What is this?". */
export function HealthHeadline({ health, tiles, asOfTime }: { health: Health; tiles: Tile[]; asOfTime?: string }) {
  const text = !health.targets_set
    ? "Targets not set yet: values shown without a status."
    : `${health.green} of ${health.measured} measured indicators green · ${health.amber} amber · ${health.red} red · ${health.not_set} target not set`;
  const indicators = tiles.filter((t) => t.status);
  return (
    <div className="ins-health">
      <div className="ins-health-row">
        <p className="ins-health-line">
          <strong>Hospital workflow health</strong>
          <span>{text}{health.no_data ? ` · ${health.no_data} no data (not counted)` : ""}</span>
        </p>
        {asOfTime ? <span className="ins-chip">as of {asOf(asOfTime)}</span> : null}
        {health.targets_note ? <span className="ins-provisional">{health.targets_note}</span> : null}
      </div>
      <details className="ins-explain">
        <summary>What is this?</summary>
        <div className="ins-explain-body">
          <p>
            A quick reading of whether the hospital's work queues are under control right now. It measures workflow only
            (alerts, tasks, notes waiting for review, discharges held up, billing gaps and the hospital system link). It is
            not a clinical-quality score and says nothing about the quality of care.
          </p>
          {health.targets_note ? (
            <p className="ins-provisional-p"><strong>{health.targets_note}.</strong> These limits are starting values until hospital management approves them (Decision D-9).</p>
          ) : null}
          <div className="ins-table-scroll">
            <table className="table ins-targets">
              <caption className="sr-only">Indicators, what each counts and its target</caption>
              <thead>
                <tr>
                  <th>Indicator</th><th>What is counted</th>
                  <th><StatusBadge status="green" /></th><th><StatusBadge status="amber" /></th><th><StatusBadge status="red" /></th>
                  <th>Now</th>
                </tr>
              </thead>
              <tbody>
                {indicators.map((t) => (
                  <tr key={t.key}>
                    <td className="strong">{t.label}</td>
                    <td className="muted">{t.counts}</td>
                    {t.target ? (
                      <><td>{t.target.green}</td><td>{t.target.amber}</td><td>{t.target.red}</td></>
                    ) : <td colSpan={3} className="muted">Target not set{t.label_note ? ` (${t.label_note.toLowerCase()})` : ""}</td>}
                    <td className="nowrap">{t.status ? <StatusBadge status={t.status} /> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">
            Target not set (dashed grey): the value is shown without a status. No data ("—" and a reason): the source is
            not connected or there is not enough data, and the indicator is left out of the headline count.
          </p>
        </div>
      </details>
    </div>
  );
}

/** A period figure with its change against the previous period. */
export function PeriodCard({ metric, onOpen }: { metric: MetricSummary; onOpen: () => void }) {
  const tone = changeTone(metric);
  const noWard = !!metric.not_ward_specific;
  const change = noWard ? "— not ward-specific" : metric.compare === false ? NO_COMPARISON
    : metric.current === null ? metric.reason || "No data" : changeText(metric);
  return (
    <button type="button" className="ins-card" onClick={onOpen} disabled={noWard}
      aria-label={`${metric.label}: ${noWard ? "not ward-specific" : formatValue(metric.current, metric.unit)}. ${change}.${noWard ? "" : " Show the records."}`}>
      <span className="ins-card-head">
        <span className="ins-tile-label">{metric.label}</span>
        <Basis basis={metric.basis} />
      </span>
      <span className="ins-tile-value">{noWard ? "—" : formatValue(metric.current, metric.unit)}</span>
      <span className={`ins-change is-${noWard ? "neutral" : tone}`}>{change}</span>
      {!noWard && metric.compare !== false ? <span className="ins-tile-note">previous {formatValue(metric.previous, metric.unit)}</span> : null}
    </button>
  );
}

export function Basis({ basis }: { basis: "measured" | "derived" }) {
  return (
    <span className={`ins-basis is-${basis}`} title={basis === "measured" ? "A direct count of records" : "Calculated from two or more fields"}>
      {basis === "measured" ? "Measured" : "Derived"}
    </span>
  );
}

/** Period, ward and visit-type filters, Reset, the dates compared, Refresh and the "Data as of" time. */
export function FilterBar({ wards, visits, asOfTime, onRefresh, refreshing, periodOnly, noPeriod, allTime, window: w }: {
  wards?: string[];
  visits?: string[];
  asOfTime?: string;
  onRefresh: () => void;
  refreshing?: boolean;
  periodOnly?: boolean;
  /** No filters at all, only Refresh and the as-of time (Doctors & Staff). */
  noPeriod?: boolean;
  /** Offer All time (Hospital Activity and MediBytes Performance). */
  allTime?: boolean;
  window?: InsightWindow;
}) {
  const p = useInsightParams(allTime);
  const periods = allTime ? PERIODS : PERIODS.filter((item) => item.key !== "all");
  return (
    <div className="ins-toolbar">
      <div className="ins-filters">
        {noPeriod ? null : <>
        {/* Below 600 px the period buttons become this dropdown (styles/insights.css). */}
        <label className="ins-select ins-period-select">
          <span>Period</span>
          <select value={p.period} onChange={(e) => p.update({ period: e.target.value, day: null })}>
            {periods.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
          </select>
        </label>
        <div className="segmented ins-period-buttons" role="group" aria-label="Period">
          {periods.map((item) => (
            <button key={item.key} type="button" className={p.period === item.key ? "active" : ""} aria-pressed={p.period === item.key}
              onClick={() => p.update({ period: item.key, day: null })}>{item.label}</button>
          ))}
        </div>
        {!periodOnly ? (
          <>
            <label className="ins-select">
              <span>Ward</span>
              <select value={p.ward} onChange={(e) => p.update({ ward: e.target.value || null })}>
                <option value="">All wards</option>
                {(wards || []).map((ward) => <option key={ward} value={ward}>{ward}</option>)}
              </select>
            </label>
            <label className="ins-select">
              <span>Visit type</span>
              <select value={p.visit} onChange={(e) => p.update({ visit: e.target.value || null })}>
                <option value="">All visit types</option>
                {(visits || []).map((visit) => <option key={visit} value={visit}>{visit}</option>)}
              </select>
            </label>
          </>
        ) : null}
        <button type="button" className="btn btn-sm" onClick={p.reset}>Reset</button>
        {p.ward && !periodOnly ? (
          <button type="button" className="chip active" onClick={() => p.update({ ward: null })} aria-label={`Remove ward filter ${p.ward}`}>
            Ward: {p.ward}<span className="chip-x" aria-hidden="true"><Icon name="close" size={12} /></span>
          </button>
        ) : null}
        </>}
      </div>
      <div className="ins-toolbar-end">
        {w ? <span className="ins-range">{windowText(w)}</span> : null}
        <button type="button" className="btn btn-sm" onClick={onRefresh} disabled={refreshing}>
          <Icon name="refresh" size={14} /> {refreshing ? "Refreshing…" : "Refresh"}
        </button>
        {asOfTime ? <span className="ins-asof">Data as of {asOf(asOfTime)}</span> : null}
      </div>
    </div>
  );
}

/** Loading, error and empty states for one section. */
export function SectionState({ loading, error, onRetry, empty, emptyText, children }: {
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  empty?: boolean;
  emptyText?: string;
  children: ReactNode;
}) {
  if (loading) return <Skeleton count={3} />;
  if (error) {
    return (
      <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={onRetry}>Try again</button>}>
        Could not load this section. {(error as Error).message}
      </Banner>
    );
  }
  if (empty) return <p className="his-box-empty">{emptyText || "Nothing to show for these filters."}</p>;
  return <>{children}</>;
}
