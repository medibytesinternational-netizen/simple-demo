// UX-01: recently opened patients in the offline preview (no server): patient IDs only, this browser tab's
// session only (sessionStorage), cleared whenever the open patient is cleared. Signed-in staff have their own list
// on the server instead (useRecents.ts, routes/recent_patients.py).
const KEY = "mb.recent.patients";
const MAX = 5;
const CHANGED = "mb:recents";

export function recentPatientIds(): string[] {
  try {
    const raw = JSON.parse(window.sessionStorage.getItem(KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((id) => typeof id === "string").slice(0, MAX) : [];
  } catch { return []; }
}

export function rememberPatient(id: string) {
  const next = [id, ...recentPatientIds().filter((x) => x !== id)].slice(0, MAX);
  try { window.sessionStorage.setItem(KEY, JSON.stringify(next)); } catch { /* storage blocked */ }
  window.dispatchEvent(new Event(CHANGED));
}

export function clearRecents() {
  try { window.sessionStorage.removeItem(KEY); window.sessionStorage.removeItem("mb.icu.lastDevice"); } catch { /* storage blocked */ }
  window.dispatchEvent(new Event(CHANGED));
}

export const RECENTS_EVENT = CHANGED;
