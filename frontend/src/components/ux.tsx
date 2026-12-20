import { useState, type ReactNode } from "react";
import { Icon } from "./icons";
import { ALL_ITEMS } from "./modules";
import { Menu, MenuItem } from "./ui";
import { canSee, currentRole } from "./roles";
import { useOpenChart } from "./openChart";

// UX Phase 1 building blocks (MediBytes UX Improvement Proposal, 15 Dec 2026). Presentation only: none of these
// reads anything the screens did not already have, and none decides what a role may do (the server still does).

/** UX-12: a counter that filters the rows already on screen. Click again to clear. */
export function FilterChip({ label, count, active, onClick, tone }: { label: string; count: number; active: boolean; onClick: () => void; tone?: "critical" | "warning" }) {
  return (
    <button type="button" className={`chip-filter${tone ? ` tone-${tone}` : ""}`} aria-pressed={active} onClick={onClick}>
      <b>{count}</b> {label}
    </button>
  );
}

export type StatusTone = "neutral" | "critical" | "warning" | "info" | "success";
// A shape per tone, so status never depends on colour alone (UX-19). Escapes keep this file ASCII.
const GLYPH: Record<StatusTone, string> = { critical: "▲", warning: "◆", info: "◉", success: "✓", neutral: "○" };

/** UX-19: icon + word + colour. The word is the existing status text, unchanged. */
export function StatusLabel({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return <span className={`status-label tone-${tone}`}><span className="status-glyph" aria-hidden="true">{GLYPH[tone]}</span>{children}</span>;
}

/** UX-19: the key under a table that uses StatusLabel. */
export function StatusKey({ tones }: { tones: StatusTone[] }) {
  const WORD: Record<StatusTone, string> = { critical: "Critical", warning: "Overdue task or alert", info: "Review or confirm", success: "Stable", neutral: "Discharged" };
  return (
    <p className="status-key" aria-label="Status key">
      {tones.map((tone) => <span key={tone}><StatusLabel tone={tone}>{WORD[tone]}</StatusLabel></span>)}
    </p>
  );
}

/** UX-29: why a role has no button here, and who does. Shown only where the screen already hides or disables the action. */
export function WhoNote({ children }: { children: ReactNode }) {
  return <p className="who-note" role="note"><Icon name="info" size={15} /><span>{children}</span></p>;
}

/** UX-25: live count toward a minimum length. The rule itself (minimum, trimming) stays where it is. */
export function CharCounter({ id, value, min }: { id?: string; value: string; min: number }) {
  const length = value.trim().length;
  const ok = length >= min;
  return (
    <div id={id} className={`char-count ${ok ? "is-ok" : length ? "is-short" : ""}`} aria-live="polite">
      {ok ? `${length} characters (at least ${min} needed)` : `${length} of at least ${min} characters`}
    </div>
  );
}

/** UX-03: pages a patient can be opened on, in the order the proposal shows them. Only pages the role may open are offered. */
const OPEN_ON = ["alerts", "tasks", "labs", "meds", "inbound", "discharge"];

/** "Open on..." menu: opens the patient directly on one of the role's own pages (same navigation as Open patient). */
export function OpenOnMenu({ patientId, patientName }: { patientId: string; patientName: string }) {
  const openChart = useOpenChart();
  const role = currentRole();
  const items = role ? OPEN_ON.flatMap((id) => (canSee(role, id) ? ALL_ITEMS.filter((item) => item.id === id) : [])) : [];
  if (!items.length) return null;
  return (
    <Menu label="Open on…" ariaLabel={`Open ${patientName} on another page`} buttonClass="btn btn-sm btn-ghost" align="right">
      {(close) => (
        <>
          <div className="menu-label">Open {patientName} on</div>
          {items.map((item) => <MenuItem key={item.id} onSelect={() => { close(); openChart(patientId, item.to); }}>{item.label}</MenuItem>)}
        </>
      )}
    </Menu>
  );
}

/** UX-21: a technical ID, small and secondary. Click copies it and says so. The ID itself is not removed or changed. */
export function CopyId({ value }: { value: string }) {
  const [done, setDone] = useState(false);
  const copy = (event: { stopPropagation: () => void }) => {
    event.stopPropagation();
    void navigator.clipboard?.writeText(value).then(() => { setDone(true); window.setTimeout(() => setDone(false), 1500); }, () => {});
  };
  return (
    <button type="button" className="copy-id mono" onClick={copy} title="Click to copy this ID" aria-label={`Copy ID ${value}`}>
      {done ? "Copied" : value}
      <span className="sr-only" role="status">{done ? " copied to the clipboard" : ""}</span>
    </button>
  );
}
