import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { BACKEND_UNREACHABLE, apiFetch, session } from "../api";
import { formatHospitalDateTime } from "../dates";
import type { Meta } from "../types";
import { describeWrite, subscribeApi } from "./feedback";
import { Icon } from "./icons";
import { ALL_ITEMS } from "./modules";
import { canSee, currentRole } from "./roles";

type Toast = {
  id: number;
  kind: "success" | "refused" | "network";
  title: string;
  lines: string[];
  detail?: string;
  link?: { label: string; to: string };
};

let counter = 0;

/**
 * Success, refusal and network feedback after a write (UX-28, UX-30). Success names what happened, the open patient and
 * who did it, and a time only when the request or answer carries one. A refusal keeps the HTTP status and the server's
 * own words and says nothing was changed. A lost connection never replays the write by itself: the first attempt may have
 * reached the server, and a second dose or reading would be wrong. The entry stays on screen; "Try again" only checks
 * that the connection is back.
 */
export function Toaster() {
  const queryClient = useQueryClient();
  const [toasts, setToasts] = useState<Toast[]>([]);

  const add = (toast: Omit<Toast, "id">, autoCloseMs?: number) => {
    const id = ++counter;
    setToasts((items) => [...items.slice(-3), { ...toast, id }]);
    if (autoCloseMs) window.setTimeout(() => setToasts((items) => items.filter((item) => item.id !== id)), autoCloseMs);
    return id;
  };
  const close = (id: number) => setToasts((items) => items.filter((item) => item.id !== id));

  useEffect(() => subscribeApi((event) => {
    if (event.kind === "write") {
      const found = describeWrite(event);
      if (!found) return;
      const meta = queryClient.getQueryData<Meta>(["meta"]);
      const open = session.patient();
      const patient = meta?.patient && (!open || meta.patient.id === open) ? meta.patient.name : "";
      const who = session.signedIn()?.name;
      const role = currentRole();
      const target = found.page && role && canSee(role, found.page) ? ALL_ITEMS.find((item) => item.id === found.page) : undefined;
      add({
        kind: "success",
        title: found.what,
        lines: [[patient, who ? `by ${who}` : "", found.time ? formatHospitalDateTime(found.time) : ""].filter(Boolean).join(" · ")].filter(Boolean),
        link: target ? { label: `View in ${target.label}`, to: target.to } : undefined,
      }, 8000);
    } else if (event.status === 403) {
      add({
        kind: "refused",
        title: "Not saved: your role is not allowed to do this",
        lines: ["Nothing was changed."],
        detail: `HTTP ${event.status} · The server said: ${event.message}`,
      });
    } else if (event.status === 0 || event.message === BACKEND_UNREACHABLE) { // no answer at all, or the proxy saying the server is down
      add({
        kind: "network",
        title: "Connection lost",
        lines: ["What you typed is still on screen. The request may or may not have reached the server. Before you try the action again, check the record to see whether it was saved, so it is not entered twice."],
        detail: event.message,
      });
    }
  }), [queryClient]);

  const tryAgain = async (toast: Toast) => {
    try {
      await apiFetch("/auth/me");
      close(toast.id);
      add({ kind: "success", title: "The connection is back", lines: ["Nothing was sent again. Check whether your earlier action was saved before you do it again."] }, 12000);
    } catch {
      // still offline: the notice stays
    }
  };

  if (!toasts.length) return null;
  return (
    <div className="toaster" aria-label="Notifications">
      {toasts.map((toast) => (
        <div key={toast.id} className={`toast ${toast.kind}`} role={toast.kind === "success" ? "status" : "alert"}>
          <div className="toast-head">
            <span className="toast-title">{toast.title}</span>
            <button type="button" className="toast-close" aria-label="Dismiss notification" onClick={() => close(toast.id)}><Icon name="close" size={14} /></button>
          </div>
          {toast.lines.map((line) => <div key={line} className="toast-line">{line}</div>)}
          {toast.detail ? <div className="toast-detail">{toast.detail}</div> : null}
          {toast.link || toast.kind === "network" ? (
            <div className="toast-actions">
              {toast.link ? <Link className="btn btn-sm" to={toast.link.to} onClick={() => close(toast.id)}>{toast.link.label}</Link> : null}
              {toast.kind === "network" ? <button type="button" className="btn btn-sm btn-primary" onClick={() => void tryAgain(toast)}>Try again</button> : null}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
