import { useEffect, useRef } from "react";
import { ALL_ITEMS } from "./modules";
import { canSee, type AppRole } from "./roles";
import { useDialog } from "./ui/useDialog";

/**
 * UX-09 / UX-10: keyboard shortcuts. Keys only move around and focus things. No key acknowledges, approves,
 * rejects, dismisses or signs: those stay on their buttons. Ctrl+Enter only presses the Save button of a
 * data-entry form that marks itself with data-entry-form and its button with data-save.
 */
export const GO_KEYS: { key: string; page: string }[] = [
  { key: "d", page: "dashboard" },
  { key: "p", page: "patients" },
  { key: "a", page: "alerts" },
  { key: "t", page: "tasks" },
  { key: "l", page: "labs" },
  { key: "m", page: "meds" },
  { key: "i", page: "inbound" },
  { key: "c", page: "discharge" },
];

/** The G-key pages this role may open: the same rule as the sidebar. */
export const goKeysFor = (role: AppRole) =>
  GO_KEYS.flatMap((g) => { const item = ALL_ITEMS.find((i) => i.id === g.page); return item && canSee(role, g.page) ? [{ ...g, item }] : []; });

const typing = (el: EventTarget | null) => {
  const node = el as HTMLElement | null;
  return !!node && (/^(INPUT|TEXTAREA|SELECT)$/.test(node.tagName) || node.isContentEditable);
};

const visibleRows = () => Array.from(document.querySelectorAll<HTMLTableRowElement>(".content-scroll table tbody tr")).filter((r) => r.offsetParent !== null && r.cells.length > 1);

export function useShortcuts({ role, go, openHelp }: { role: AppRole; go: (to: string) => void; openHelp: () => void }) {
  const chord = useRef<number | null>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // Ctrl+Enter: save a data-entry form, nothing else.
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        const form = (e.target as HTMLElement | null)?.closest?.("[data-entry-form]");
        const save = form?.querySelector<HTMLButtonElement>("[data-save]");
        if (save && !save.disabled) { e.preventDefault(); save.click(); }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
      if (document.querySelector("[role=dialog], .menu-popover, [role=menu]") && e.key !== "?") return;

      if (chord.current) {
        window.clearTimeout(chord.current); chord.current = null;
        const hit = goKeysFor(role).find((g) => g.key === e.key.toLowerCase());
        if (hit) { e.preventDefault(); go(hit.item.to); }
        return;
      }
      if (e.key === "?") { e.preventDefault(); openHelp(); return; }
      if (e.key === "g") { chord.current = window.setTimeout(() => { chord.current = null; }, 1200); return; }
      if (e.key === "/") {
        const box = document.querySelector<HTMLInputElement>("[data-table-filter]");
        if (box) { e.preventDefault(); box.focus(); box.select(); }
        return;
      }
      if (e.key === "j" || e.key === "k") {
        const rows = visibleRows();
        if (!rows.length) return;
        e.preventDefault();
        const at = rows.findIndex((r) => r.classList.contains("row-active"));
        const next = e.key === "j" ? Math.min(rows.length - 1, at + 1) : Math.max(0, at < 0 ? 0 : at - 1);
        rows.forEach((r) => r.classList.remove("row-active"));
        rows[next].classList.add("row-active");
        rows[next].tabIndex = -1;
        rows[next].focus({ preventScroll: true });
        rows[next].scrollIntoView({ block: "nearest" });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("keydown", onKey); if (chord.current) window.clearTimeout(chord.current); };
  }, [role, go, openHelp]);
}

/** The ? overlay. Lists only what this role can use. */
export function ShortcutHelp({ role, onClose }: { role: AppRole; onClose: () => void }) {
  const ref = useDialog<HTMLDivElement>(onClose, { initialFocus: "button" });
  const pages = goKeysFor(role);
  const row = (keys: string[], text: string) => (
    <tr key={text}><td className="sc-keys">{keys.map((k, i) => <span key={i}>{i ? " then " : ""}<kbd>{k}</kbd></span>)}</td><td>{text}</td></tr>
  );
  return (
    <div className="sc-backdrop">
      <button type="button" className="sc-dismiss" tabIndex={-1} aria-label="Close" onClick={onClose} />
      <div ref={ref} className="sc-panel" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" tabIndex={-1}>
        <div className="sc-head">
          <h2>Keyboard shortcuts</h2>
          <button type="button" className="btn btn-sm" onClick={onClose}>Close (Esc)</button>
        </div>
        <p className="small muted">Keys only move around. They never acknowledge, approve, reject, dismiss or sign: those stay on their buttons.</p>
        <table className="sc-table"><tbody>
          {row(["Ctrl+K"], "Search patients, pages and quick actions")}
          {row(["?"], "Show this list")}
          {row(["/"], "Jump to the table filter on this page")}
          {row(["J"], "Next row in the table")}
          {row(["K"], "Previous row in the table")}
          {row(["Tab"], "Reach the row's own button")}
          {row(["Ctrl+Enter"], "Save a data-entry form (a reading, a dose, a task). Never on approve, sign or dismiss.")}
          {row(["Esc"], "Close a menu or dialog")}
          {pages.map((g) => row(["G", g.key.toUpperCase()], `Go to ${g.item.label}`))}
        </tbody></table>
        <p className="small muted">Single letters are ignored while you type in a field.</p>
      </div>
    </div>
  );
}
