import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { get } from "../../api";
import { Banner, Skeleton } from "../../components/ui";
import { ALL_ITEMS } from "../../components/modules";
import { canSee, currentRole } from "../../components/roles";
import { DEMO_MODE } from "../../demo/config";
import { formatHospitalDateTime, parseHospitalDateTime } from "../../dates";
import type { MyWork, PatientInCare } from "./types";

/** Every list on the Junior and Nurse dashboards comes from this one read (a part the role may not have is simply absent). */
export function useMyWork(enabled = true) {
  return useQuery<MyWork>({ queryKey: ["my-work"], queryFn: () => get<MyWork>("/my-work"), refetchInterval: 60_000, enabled });
}

export function usePatientsInCare() {
  return useQuery<{ patients: PatientInCare[] }>({ queryKey: ["hospital-patients"], queryFn: () => get("/hospital/patients") });
}

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
export const place = (r?: { ward?: string | null; bed?: string | null }) => (r ? [r.ward, r.bed].filter(Boolean).join(" · ") : "") || "-";

/** The same words the hospital dashboard uses for a patient's state. ``pending_drafts`` is only on the Senior's richer rows. */
export function patientStatus(row: { encounter_status: string; critical_alerts: number; overdue_tasks: number; open_alerts: number; pending_drafts?: number }):
  { tone: "neutral" | "critical" | "warning" | "info" | "success"; text: string } {
  if (row.encounter_status === "discharged") return { tone: "neutral", text: "Discharged" };
  if (row.critical_alerts) return { tone: "critical", text: "Critical" };
  if (row.overdue_tasks) return { tone: "warning", text: "Task overdue" };
  if (row.open_alerts) return { tone: "warning", text: "Alert" };
  if (row.pending_drafts) return { tone: "info", text: "Review" };
  return { tone: "success", text: "Stable" };
}

/** "Overdue 2 h" / "Overdue 30 min", or the due time; "-" when the task has no due time. */
export function dueLabel(due: string | null, asOf: string): { text: string; overdue: boolean } {
  const dueAt = parseHospitalDateTime(due)?.getTime();
  const now = parseHospitalDateTime(asOf)?.getTime();
  if (dueAt === undefined || now === undefined) return { text: "-", overdue: false };
  const minutes = Math.round((now - dueAt) / 60000);
  if (minutes > 0) return { text: `Overdue ${minutes < 60 ? `${minutes} min` : `${Math.round(minutes / 60)} h`}`, overdue: true };
  return { text: formatHospitalDateTime(due), overdue: false };
}

/** A plain count tile (no health colours: thresholds exist only for the Admin's indicators). ``to`` is the id of the section it scrolls to. */
export function CountTile({ label, value, note, to, onClick }: { label: string; value: number; note: string; to?: string; onClick?: () => void }) {
  const body = (
    <>
      <span className="ins-tile-label">{label}</span>
      <span className="ins-tile-value">{value}</span>
      <span className="ins-tile-note">{note}</span>
    </>
  );
  return to || onClick ? (
    <button type="button" className="ins-tile is-plain" aria-label={`${label}: ${value}. ${note}`}
      onClick={onClick || (() => document.getElementById(to!)?.scrollIntoView({ block: "start" }))}>{body}</button>
  ) : <div className="ins-tile is-plain" role="group" aria-label={`${label}: ${value}`}>{body}</div>;
}

/** A panel. ``purpose`` is the one line that says what the panel is for (UX-34). */
export function Box({ id, title, purpose, children }: { id?: string; title: ReactNode; purpose?: string; children: ReactNode }) {
  return (
    <section className="his-box" id={id}>
      <h2 className="his-box-title">{title}</h2>
      {purpose ? <p className="his-box-purpose">{purpose}</p> : null}
      {children}
    </section>
  );
}

/** The Netlify preview has no server, so a list it has no captured data for is not an error: say so plainly instead. Never true in a real build. */
export const isPreviewGap = (error: unknown) => DEMO_MODE && (error as { status?: number } | null)?.status === 404;

export function PreviewNotice() {
  return <Banner tone="info" role="status">This dashboard requires the live MediBytes backend. Some dashboard information is unavailable in the preview.</Banner>;
}

/** Loading, error (with a retry) and the empty message, around a table or list. */
export function Rows({ loading, error, onRetry, empty, count, children }:
  { loading: boolean; error: unknown; onRetry: () => void; empty: ReactNode; count: number; children: ReactNode }) {
  if (loading) return <Skeleton variant="rows" count={3} />;
  if (isPreviewGap(error)) return <PreviewNotice />;
  if (error) return <Banner tone="danger" role="alert" actions={<button type="button" className="btn btn-sm" onClick={onRetry}>Try again</button>}>This could not be loaded. {(error as Error).message}</Banner>;
  return count ? <>{children}</> : <p className="his-box-empty">{empty}</p>;
}

/** UX-31: when this dashboard's data was really loaded (react-query's own time) and a manual refresh. Shows nothing until there is a time. */
export function Updated({ at, onRefresh, fetching }: { at: number; onRefresh: () => void; fetching: boolean }) {
  if (!at) return null;
  const time = new Date(at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
  return (
    <span className="dash-updated" role="status">
      Updated {time} <button type="button" className="btn btn-sm btn-ghost" onClick={onRefresh} disabled={fetching}>{fetching ? "Refreshing..." : "Refresh"}</button>
    </span>
  );
}

/** A link to an existing page, shown only if this role may open it (an empty state's next step). */
export function NextLink({ page, children }: { page: string; children: ReactNode }) {
  const role = currentRole();
  const item = ALL_ITEMS.find((i) => i.id === page);
  return role && item && canSee(role, page) ? <Link to={item.to}>{children}</Link> : null;
}

/** A link-styled action that opens a patient on one page (the dashboards only read; the page checks the permission). */
export function OpenButton({ label, onClick, to }: { label: string; onClick?: () => void; to?: string }) {
  return to ? <Link className="btn btn-sm" to={to}>{label}</Link> : <button type="button" className="btn btn-sm" onClick={onClick}>{label}</button>;
}
