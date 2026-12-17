// UX-28 / UX-30: what the app tells the person after a write. The API layer (api.ts) announces every write that
// succeeded and every write the server refused or could not be reached for; the Toaster (Toaster.tsx) shows it.
// Nothing here changes a request, a response or an error: the server's own message is carried through unchanged.

export type ApiEvent =
  | { kind: "write"; method: string; path: string; body: unknown; data: any }
  | { kind: "fail"; method: string; path: string; status: number; message: string };

const listeners = new Set<(event: ApiEvent) => void>();

export function subscribeApi(listener: (event: ApiEvent) => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function announceApi(event: ApiEvent) {
  listeners.forEach((listener) => listener(event));
}

type Notice = {
  method: string;
  path: RegExp;
  what: (body: any, data: any) => string;
  /** Navigation item id (modules.ts) of the page that shows the record, for the "View in ..." link. */
  page?: string;
};

// Wording follows what the screens already say. Only writes listed here get a success notice.
const TASK_STATUS: Record<string, string> = { accepted: "Task accepted", in_progress: "Task started", completed: "Task completed" };
export const WRITE_NOTICES: Notice[] = [
  { method: "POST", path: /^\/alerts\/[^/]+\/acknowledge$/, what: () => "Alert acknowledged", page: "alerts" },
  { method: "POST", path: /^\/alerts\/[^/]+\/dismiss$/, what: () => "Alert dismissed with a reason", page: "alerts" },
  { method: "POST", path: /^\/tasks$/, what: () => "Task assigned", page: "tasks" },
  { method: "POST", path: /^\/tasks\/[^/]+\/acknowledge$/, what: () => "Task acknowledged", page: "tasks" },
  { method: "PATCH", path: /^\/tasks\/[^/]+$/, what: (body) => TASK_STATUS[body?.status] || "Task updated", page: "tasks" },
  { method: "POST", path: /^\/tasks\/[^/]+\/urgent$/, what: () => "Task marked urgent", page: "tasks" },
  { method: "POST", path: /^\/tasks\/[^/]+\/escalate$/, what: () => "Task escalated", page: "tasks" },
  { method: "POST", path: /^\/tasks\/[^/]+\/reopen$/, what: () => "Task reopened", page: "tasks" },
  { method: "POST", path: /^\/labs\/[^/]+\/review$/, what: () => "Lab result marked reviewed", page: "labs" },
  { method: "POST", path: /^\/medications\/orders\/[^/]+\/administrations$/, what: () => "Dose recorded", page: "meds" },
  { method: "POST", path: /^\/icu\/readings$/, what: (_b, data) => (data?.duplicate ? "Already recorded, nothing was added" : "Reading recorded"), page: "icu" },
  { method: "POST", path: /^\/drafts\/[^/]+\/approve$/, what: () => "Draft approved" },
  { method: "POST", path: /^\/drafts\/[^/]+\/reject$/, what: () => "Draft rejected" },
  { method: "POST", path: /^\/documents\/[^/]+\/commit$/, what: () => "Report values confirmed", page: "inbound" },
];

/** A time only when the request or the server's answer already carries one. Never the browser's clock. */
const TIME_KEYS = ["recorded_at", "acknowledged_at", "reviewed_at", "approved_at", "created_at"];
export function timeIn(body: any, data: any): string | null {
  for (const source of [data, body]) {
    if (source && typeof source === "object") {
      for (const key of TIME_KEYS) if (typeof source[key] === "string" && source[key]) return source[key];
    }
  }
  return null;
}

export function describeWrite(event: Extract<ApiEvent, { kind: "write" }>) {
  const entry = WRITE_NOTICES.find((item) => item.method === event.method && item.path.test(event.path.split("?")[0]));
  if (!entry) return null;
  let body: any = event.body;
  if (typeof body === "string") { try { body = JSON.parse(body); } catch { body = null; } }
  return { what: entry.what(body, event.data), page: entry.page, time: timeIn(body, event.data) };
}
