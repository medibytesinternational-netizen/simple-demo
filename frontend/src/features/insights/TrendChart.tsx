import { useState } from "react";
import { dayLabel, formatValue } from "./state";
import type { SeriesPoint } from "./types";

const W = 640;
const H = 200;
const PAD = { top: 14, right: 14, bottom: 28, left: 40 };

/**
 * This period (solid) against the previous period (dashed), one point per hospital day; a single day
 * (Today) is drawn as paired bars. Hover shows both values; clicking a day with records opens them.
 * "Show data table" swaps the chart for a table with the same numbers.
 */
export function TrendChart({ series, unit = "", label, onDay }: {
  series: SeriesPoint[];
  unit?: string;
  label: string;
  onDay?: (day: string) => void;
}) {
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
  const clickable = (p: SeriesPoint) => !!onDay && !!p.current;
  const point = hover !== null ? series[hover] : null;

  return (
    <div className="ins-chart">
      <div className="ins-chart-head">
        <span className="ins-legend"><span className="ins-key solid" aria-hidden="true" /> This period</span>
        <span className="ins-legend"><span className="ins-key dashed" aria-hidden="true" /> Previous period</span>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAsTable((v) => !v)} aria-pressed={asTable}>
          {asTable ? "Show chart" : "Show data table"}
        </button>
      </div>
      {asTable ? (
        <table className="table">
          <caption className="sr-only">{label} by day</caption>
          <thead><tr><th>Day</th><th className="right">This period</th><th>Same day, previous period</th><th className="right">Previous</th><th /></tr></thead>
          <tbody>
            {series.map((p) => (
              <tr key={p.day}>
                <td>{dayLabel(p.day)}</td>
                <td className="right strong">{formatValue(p.current, unit)}</td>
                <td className="muted">{dayLabel(p.previous_day)}</td>
                <td className="right">{formatValue(p.previous, unit)}</td>
                <td className="right">{clickable(p) ? <button type="button" className="btn btn-sm" onClick={() => onDay!(p.day)}>Records</button> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="ins-chart-plot">
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${label}: this period against the previous period, by day`}>
            {ticks.map((t, i) => (
              <g key={i}>
                <line className="trend-grid" x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
                <text className="ins-axis" x={PAD.left - 6} y={y(t) + 4} textAnchor="end">{t}</text>
              </g>
            ))}
            {series.length === 1 ? (
              <>
                {(["previous", "current"] as const).map((key, k) => {
                  const v = series[0][key] ?? 0;
                  const bx = x(0) + (k === 0 ? -46 : 6);
                  return <rect key={key} className={`ins-bar ${key}`} x={bx} y={y(v)} width={40} height={Math.max(0, PAD.top + innerH - y(v))} />;
                })}
              </>
            ) : (
              <>
                <path className="ins-line previous" d={path("previous")} />
                <path className="ins-line current" d={path("current")} />
                {series.map((p, i) => (p.current === null ? null : (
                  <circle key={p.day} className="trend-point" cx={x(i)} cy={y(p.current)} r={hover === i ? 5 : 3.5} />
                )))}
              </>
            )}
            {series.map((p, i) => {
              const step = series.length === 1 ? 120 : innerW / Math.max(1, series.length - 1);
              const label = series.length <= 8 || i % Math.ceil(series.length / 8) === 0 || i === series.length - 1;
              return (
                <g key={`hit-${p.day}`}>
                  {label ? <text className="ins-axis" x={x(i)} y={H - 8} textAnchor="middle">{dayLabel(p.day).replace(/^\w+ /, "")}</text> : null}
                  <rect
                    className={`ins-hit${clickable(p) ? " is-clickable" : ""}`}
                    x={x(i) - step / 2} y={PAD.top} width={step} height={innerH}
                    onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}
                    onClick={() => clickable(p) && onDay!(p.day)}
                  />
                </g>
              );
            })}
          </svg>
          {point ? (
            <div className="ins-tip" role="status">
              <strong>{dayLabel(point.day)}: {formatValue(point.current, unit)}</strong>
              <span>Previous ({dayLabel(point.previous_day)}): {formatValue(point.previous, unit)}</span>
              {clickable(point) ? <span className="muted">Click to see the records</span> : null}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
