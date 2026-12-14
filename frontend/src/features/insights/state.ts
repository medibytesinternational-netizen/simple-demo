import { useSearchParams } from "react-router-dom";
import { formatHospitalDateTime } from "../../dates";
import type { MetricSummary, Period } from "./types";

export const PERIODS: { key: Period; label: string }[] = [
  { key: "today", label: "Today" },
  { key: "7d", label: "Last 7 days" },
  { key: "30d", label: "Last 30 days" },
];
const DEFAULT_PERIOD: Period = "7d";

/**
 * Page state kept in the URL (?period=&ward=&visit=&panel=&day=&rule=&metric=), so browser Back returns to
 * the same filters and reopens the drawer that was open.
 */
export function useInsightParams() {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period");
  const period: Period = raw === "today" || raw === "30d" || raw === "7d" ? raw : DEFAULT_PERIOD;
  const read = (key: string) => params.get(key) || "";
  const update = (next: Record<string, string | null>, push = false) => {
    const merged = new URLSearchParams(params);
    Object.entries(next).forEach(([key, value]) => (value ? merged.set(key, value) : merged.delete(key)));
    if (merged.get("period") === DEFAULT_PERIOD) merged.delete("period");
    setParams(merged, { replace: !push });
  };
  return {
    period,
    ward: read("ward"),
    visit: read("visit"),
    panel: read("panel"),
    day: read("day"),
    rule: read("rule"),
    metric: read("metric"),
    person: read("person"),
    update,
    /** Opening a drawer is a history step: Back from a patient page comes back to it. */
    open: (panel: string, extra: Record<string, string | null> = {}) => update({ panel, day: null, rule: null, ...extra }, true),
    close: () => update({ panel: null, day: null, rule: null }),
    reset: () => setParams(new URLSearchParams(), { replace: true }),
  };
}

/** Query string for the insights API from the page filters. */
export function query(values: Record<string, string | number | null | undefined>) {
  const out = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== "") out.set(key, String(value));
  });
  const text = out.toString();
  return text ? `?${text}` : "";
}

export const asOf = (value?: string) => (value ? formatHospitalDateTime(value, "en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
export const when = (value?: string | null) => (value ? formatHospitalDateTime(value, "en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
export const dayLabel = (day: string) => formatHospitalDateTime(day, "en-GB", { weekday: "short", day: "2-digit", month: "short" });
export const inr = (value: number) => `₹${Math.round(value).toLocaleString("en-IN")}`;

export function formatValue(value: number | null | undefined, unit = "") {
  if (value === null || value === undefined) return "—";
  if (unit === "INR") return inr(value);
  if (unit === "%") return `${value}%`;
  if (unit === "h") return `${value} h`;
  return value.toLocaleString("en-IN");
}

/** "▲ 3 (+50%)", or the number change alone when there is nothing earlier to compare with (Decision D-12). */
export function changeText(metric: Pick<MetricSummary, "change" | "change_pct" | "no_previous" | "unit" | "current">) {
  if (metric.change === null || metric.current === null) return "No previous data yet";
  if (metric.change === 0) return metric.no_previous ? "No change · no previous data yet" : "No change";
  const arrow = metric.change > 0 ? "▲" : metric.change < 0 ? "▼" : "■";
  const unit = metric.unit === "%" ? " pts" : metric.unit === "h" ? " h" : "";
  const number = `${arrow} ${Math.abs(metric.change).toLocaleString("en-IN")}${unit}`;
  if (metric.no_previous) return `${number} · no previous data yet`;
  return metric.change_pct === null ? number : `${number} (${metric.change_pct > 0 ? "+" : ""}${metric.change_pct}%)`;
}
