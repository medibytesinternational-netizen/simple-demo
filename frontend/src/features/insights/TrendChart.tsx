import { useState } from "react";
import { Basis } from "./parts";
import { NO_COMPARISON, changeText, changeTone, dayLabel, formatValue, rangeLabel } from "./state";
import type { InsightWindow, MetricSummary } from "./types";

const W = 640;
const H = 220;
const PAD = { top: 14, right: 14, bottom: 28, left: 40 };

/**
 * This period (solid) against the previous period (dashed), one point per hospital day; Today is drawn as
 * paired bars (today so far against yesterday to the same time). Hover shows both values; clicking a day
 * with records opens them (days with 0 are not clickable). "Show data table" swaps in a table.
 */
export function TrendChart({ metric, window: w, onDay }: {
  metric: MetricSummary;
  window?: InsightWindow;
  onDay?: (day: string) => void;
}) {
  const series = metric.series || [];
  const unit = metric.unit;
  const compare = metric.compare !== false;
  const [asTable, setAsTable] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const values = series.flatMap((p) => [p.current, p.previous]).filter((v): v is number => v !== null);
  const max = Math.max(1, ...values);
  const innerW = W - PAD.left - PAD.right;
  const innerH = H - PAD.top - PAD.bottom;
  const x = (i: number) => PAD.left + (series.length === 1 ? innerW / 2 : (i * innerW) / (series.length - 1));
  const y = (v: number) => PAD.top + innerH - (v / max) * innerH;
  const path = (key: "current" | "previous") => {
    let d = "";
    series.forEach((p, i) => {
      const v = p[key];
      if (v === null) return;
      d += `${d ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    });
    return d;
  };
  const ticks = [0, max / 2, max].map((v) => (unit === "" ? Math.round(v) : Math.round(v * 10) / 10));
  // Only counts open a day's records; rates and medians open the records they are calculated from.
  const clickable = (i: number) => !!onDay && !!series[i]?.current;
  const point = hover !== null ? series[hover] : null;
  const noun = metric.noun || "records";
  // "1 discharge", "4 discharges", "1 summary".
  const one = (word: string) => word.replace(/ies$/, "y").replace(/s$/, "");
  const count = (v: number | null) => (unit ? formatValue(v, unit) : `${formatValue(v)} ${v === 1 ? one(noun) : noun}`);
  const tone = changeTone(metric);
  const perDay = unit === "%" ? "by day" : unit === "h" ? "by day" : "per day";
  const tipLeft = hover !== null ? Math.min(Math.max((x(hover) / W) * 100, 12), 88) : 0;

  return (
    <div className="ins-chart">
      <div className="ins-chart-title">
        <h3>
          {metric.label} {perDay} · {formatValue(metric.current, unit)}
          {compare ? <> vs {formatValue(metric.previous, unit)} · <span className={`ins-change is-${tone}`}>{changeText(metric)}</span></> : null}
        </h3>
        <Basis basis={metric.basis} />
      </div>
      <div className="ins-chart-head">
        <span className="ins-legend"><span className="ins-key solid" aria-hidden="true" /> {rangeLabel(w?.start ?? null, w?.end ?? null) || "This period"}</span>
        {compare ? (
          <span className="ins-legend"><span className="ins-key dashed" aria-hidden="true" /> {rangeLabel(w?.previous_start ?? null, w?.previous_end ?? null) || "Previous period"} (previous)</span>
        ) : <span className="ins-legend muted">{NO_COMPARISON}</span>}
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAsTable((v) => !v)} aria-pressed={asTable}>
          {asTable ? "Show chart" : "Show data table"}
        </button>
      </div>
      {asTable ? (
        <div className="ins-table-scroll">
          <table className="table">
            <caption className="sr-only">{metric.label} by day</caption>
            <thead><tr><th>Day</th><th className="right">This period</th>{compare ? <><th>Same day, previous period</th><th className="right">Previous</th></> : null}<th /></tr></thead>
            <tbody>
              {series.map((p, i) => (
                <tr key={p.day}>
                  <td>{dayLabel(p.day)}</td>
                  <td className="right strong">{formatValue(p.current, unit)}</td>
                  {compare ? <><td className="muted">{p.previous_day ? dayLabel(p.previous_day) : "—"}</td><td className="right">{formatValue(p.previous, unit)}</td></> : null}
                  <td className="right">{clickable(i) ? <button type="button" className="btn btn-sm" onClick={() => onDay!(p.day)}>Records</button> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="ins-chart-plot" onMouseLeave={() => setHover(null)}>
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${metric.label}: ${compare ? "this period against the previous period" : "all time"}, by day`}>
            {ticks.map((t, i) => (
              <g key={i}>
                <line className="trend-grid" x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
                <text className="ins-axis" x={PAD.left - 6} y={y(t) + 4} textAnchor="end">{t}</text>
              </g>
            ))}
            {series.length === 1 ? (
              (["previous", "current"] as const).filter((key) => compare || key === "current").map((key) => {
                const v = series[0][key] ?? 0;
                const bx = x(0) + (key === "previous" ? -50 : compare ? 6 : -22);
                return (
                  <g key={key}>
                    <rect className={`ins-bar ${key}`} x={bx} y={y(v)} width={44} height={Math.max(0, PAD.top + innerH - y(v))} />
                    <text className="ins-axis ins-bar-label" x={bx + 22} y={y(v) - 5} textAnchor="middle">{formatValue(series[0][key], unit)}</text>
                  </g>
                );
              })
            ) : (
              <>
                {compare ? <path className="ins-line previous" d={path("previous")} /> : null}
                <path className="ins-line current" d={path("current")} />
                {series.map((p, i) => (p.current === null ? null : (
                  <circle key={p.day} className={`trend-point${clickable(i) ? "" : " is-zero"}`} cx={x(i)} cy={y(p.current)} r={hover === i ? 5.5 : 3.5} />
                )))}
              </>
            )}
            {hover !== null && series.length > 1 ? <line className="ins-cursor" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + innerH} /> : null}
            {series.map((p, i) => {
              const step = series.length === 1 ? 140 : innerW / Math.max(1, series.length - 1);
              const label = series.length <= 8 || i % Math.ceil(series.length / 8) === 0 || i === series.length - 1;
              return (
                <g key={`hit-${p.day}`}>
                  {label ? <text className="ins-axis" x={x(i)} y={H - 8} textAnchor="middle">{series.length === 1 ? "Today so far" : dayLabel(p.day).replace(/^\w+ /, "")}</text> : null}
                  <rect
                    className={`ins-hit${clickable(i) ? " is-clickable" : ""}`}
                    x={x(i) - step / 2} y={PAD.top} width={step} height={innerH}
                    onMouseEnter={() => setHover(i)}
                    onClick={() => clickable(i) && onDay!(p.day)}
                  />
                </g>
              );
            })}
          </svg>
          {point ? (
            <div className="ins-tip" role="status" style={{ left: `${tipLeft}%` }}>
              <strong>{dayLabel(point.day)}: {count(point.current)}</strong>
              {compare && point.previous_day ? <span>{dayLabel(point.previous_day)} (previous): {formatValue(point.previous, unit)}</span> : null}
              <span className="muted">{clickable(hover!) ? unit ? "Click to see the records" : `Click to see the ${point.current === 1 ? "record" : `${point.current} records`}` : "No records to open"}</span>
            </div>
          ) : null}
        </div>
      )}
      <p className="ins-foot">
        {series.length === 1 ? "Today shows paired bars: today so far against yesterday to the same time. "
          : compare ? "Solid line: this period. Dashed line: the previous period, day for day. " : "One point per day since the first record. "}
        Click a day to see its records; days with 0 cannot be opened.
      </p>
    </div>
  );
}
