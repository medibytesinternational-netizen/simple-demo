import type { ReactNode } from "react";
import { Icon } from "../../components/icons";
import { Banner, Skeleton } from "../../components/ui";
import { PERIODS, asOf, changeText, formatValue, useInsightParams } from "./state";
import type { HealthStatus, MetricSummary, Tile } from "./types";

const STATUS: Record<HealthStatus, { word: string; shape: string }> = {
  green: { word: "Green", shape: "●" },
  amber: { word: "Amber", shape: "▲" },
  red: { word: "Red", shape: "■" },
  not_set: { word: "Target not set", shape: "○" },
  no_data: { word: "No data", shape: "—" },
};

/** Right-now number with its workflow-health status as colour + shape + word. Opens its records. */
export function StatusTile({ tile, onOpen }: { tile: Tile; onOpen: () => void }) {
  const status = tile.status ? STATUS[tile.status] : null;
  const breakdown = tile.breakdown ? Object.entries(tile.breakdown) : [];
  return (
    <button type="button" className={`ins-tile${tile.status ? ` is-${tile.status}` : ""}`} onClick={onOpen}
      aria-label={`${tile.label}: ${formatValue(tile.value, tile.unit)}${status ? `, ${status.word}` : ""}. Show the records.`}>
      <span className="ins-tile-label">{tile.label}</span>
      <span className="ins-tile-value">{tile.value === null ? "—" : formatValue(tile.value, tile.unit)}</span>
      {tile.label_note ? <span className="ins-flag">{tile.label_note}</span> : null}
      {tile.value === null && tile.reason ? <span className="ins-tile-note">{tile.reason}</span>
        : tile.note ? <span className="ins-tile-note">{tile.note}</span> : null}
      {breakdown.length ? (
        <span className="ins-tile-note">{breakdown.map(([ward, n]) => `${ward} ${n}`).join(" · ")}</span>
      ) : null}
      {status ? <span className="ins-status"><span aria-hidden="true">{status.shape}</span> {status.word}</span> : null}
    </button>
  );
}

/** "Hospital workflow health" line with its in-place explanation. */
export function HealthHeadline({ health, tiles }: { health: { measured: number; green: number; amber: number; red: number; not_set: number; no_data: number; targets_set: boolean }; tiles: Tile[] }) {
  const text = !health.targets_set
    ? "Targets not set yet: values shown without a status."
    : `${health.green} of ${health.measured} measured indicators green · ${health.amber} amber · ${health.red} red · ${health.not_set} target not set`;
  return (
    <div className="ins-health">
      <p className="ins-health-line"><strong>Hospital workflow health.</strong> {text}{health.no_data ? ` ${health.no_data} without data.` : ""}</p>
      <details className="ins-explain">
        <summary>What is this?</summary>
        <p>
          A quick reading of whether the hospital's work queues are under control right now. It measures workflow only
          (alerts, tasks, notes waiting for review, discharges held up, billing gaps and the hospital system link), not
          clinical quality or the quality of care.
        </p>
        <p>
          Each indicator turns Green, Amber or Red against a target approved by hospital management. No targets have
          been approved yet, so every indicator shows "Target not set" (grey, dashed). An indicator without a source
          shows "No data" with the reason, and is left out of the count.
        </p>
        <ul>
          {tiles.filter((t) => t.status).map((t) => (
            <li key={t.key}>{t.label}: {t.target ? `green up to ${t.target.green_max}, amber up to ${t.target.amber_max}` : "awaiting approval"}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/** A period figure with its change against the previous period. */
export function PeriodCard({ metric, onOpen }: { metric: MetricSummary; onOpen: () => void }) {
  const unavailable = metric.current === null;
  return (
    <button type="button" className="ins-card" onClick={onOpen} disabled={unavailable && !!metric.reason?.includes("no ward")}
      aria-label={`${metric.label}: ${formatValue(metric.current, metric.unit)}. ${changeText(metric)}. Show the records.`}>
      <span className="ins-card-head">
        <span className="ins-tile-label">{metric.label}</span>
        <Basis basis={metric.basis} />
      </span>
      <span className="ins-tile-value">{formatValue(metric.current, metric.unit)}</span>
      <span className={`ins-change ${metric.change && metric.change > 0 ? "up" : metric.change && metric.change < 0 ? "down" : ""}`}>
        {unavailable ? metric.reason || "No data" : changeText(metric)}
      </span>
      {!unavailable ? <span className="ins-tile-note">previous: {formatValue(metric.previous, metric.unit)}</span> : null}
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

/** Period, ward and visit-type filters, Reset, Refresh and the "Data as of" time. */
export function FilterBar({ wards, visits, asOfTime, onRefresh, refreshing, periodOnly }: {
  wards?: string[];
  visits?: string[];
  asOfTime?: string;
  onRefresh: () => void;
  refreshing?: boolean;
  periodOnly?: boolean;
}) {
  const p = useInsightParams();
  return (
    <div className="ins-filters">
      {/* Below 600 px the period buttons become this dropdown (styles/insights.css). */}
      <label className="ins-select ins-period-select">
        <span>Period</span>
        <select value={p.period} onChange={(e) => p.update({ period: e.target.value, day: null })}>
          {PERIODS.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
        </select>
      </label>
      <div className="segmented ins-period-buttons" role="group" aria-label="Period">
        {PERIODS.map((item) => (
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
      <button type="button" className="btn btn-sm" onClick={onRefresh} disabled={refreshing}>
        <Icon name="refresh" size={14} /> {refreshing ? "Refreshing…" : "Refresh"}
      </button>
      {asOfTime ? <span className="ins-asof">Data as of {asOf(asOfTime)}</span> : null}
      {p.ward && !periodOnly ? (
        <button type="button" className="chip active" onClick={() => p.update({ ward: null })} aria-label={`Remove ward filter ${p.ward}`}>
          Ward: {p.ward}<span className="chip-x" aria-hidden="true"><Icon name="close" size={12} /></span>
        </button>
      ) : null}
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
