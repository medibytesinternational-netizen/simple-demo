// Frontend checks for the request layer: which patient each tab sends (G2 / F-04), that stored files are
// fetched with the session headers (F-14 / 4ebf294), and that an ended session signs the page out.
// Runs in Node: each "tab" is a fresh copy of the module with its own sessionStorage and a shared localStorage.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class MemoryStorage {
  private items = new Map<string, string>();
  getItem(key: string) { return this.items.has(key) ? this.items.get(key)! : null; }
  setItem(key: string, value: string) { this.items.set(key, String(value)); }
  removeItem(key: string) { this.items.delete(key); }
  clear() { this.items.clear(); }
}

type Sent = { url: string; headers: Headers };
let shared: MemoryStorage; // localStorage: one per browser profile, every tab sees it
let sent: Sent[];

async function openTab() {
  vi.resetModules();
  const listeners: Array<(e: Event) => void> = [];
  (globalThis as any).window = {
    localStorage: shared,
    sessionStorage: new MemoryStorage(), // a new tab gets its own
    dispatchEvent: (e: Event) => { listeners.forEach((l) => l(e)); return true; },
    addEventListener: (_: string, l: (e: Event) => void) => listeners.push(l),
  };
  const api = await import("./api");
  return { api, window: (globalThis as any).window, listeners };
}

beforeEach(() => {
  shared = new MemoryStorage();
  sent = [];
  (globalThis as any).fetch = vi.fn(async (url: string, init: RequestInit) => {
    sent.push({ url, headers: new Headers(init.headers) });
    if (url.endsWith("/file")) return new Response(new Blob(["%PDF"], { type: "application/pdf" }), { status: 200 });
    if (url.includes("/expired")) return new Response(JSON.stringify({ detail: "Sign in required." }), { status: 401 });
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  (globalThis as any).URL.createObjectURL = vi.fn(() => "blob:local/1");
});

afterEach(() => {
  delete (globalThis as any).window;
});

describe("G2: the open patient belongs to the tab", () => {
  it("opening another patient in tab 2 does not change what tab 1 sends", async () => {
    const tab1 = await openTab();
    tab1.api.session.setPatient("pat_a");
    const tab2 = await openTab(); // a new tab starts on the patient opened last ...
    expect(tab2.api.session.patient()).toBe("pat_a");
    tab2.api.session.setPatient("pat_b"); // ... and then the doctor opens patient B there

    // Back in tab 1 (its own module copy and sessionStorage), a write still goes to patient A.
    (globalThis as any).window = tab1.window;
    await tab1.api.post("/notes/generate", { feature: "F4", transcript: "progress" });
    expect(sent.at(-1)!.headers.get("X-Patient-Id")).toBe("pat_a");
    expect(tab1.api.session.patient()).toBe("pat_a");

    (globalThis as any).window = tab2.window;
    await tab2.api.get("/meta");
    expect(sent.at(-1)!.headers.get("X-Patient-Id")).toBe("pat_b");
  });

  it("a refresh keeps the tab's patient, and closing a chart in one tab leaves others alone", async () => {
    const tab1 = await openTab();
    tab1.api.session.setPatient("pat_a");
    const tab2 = await openTab();
    tab2.api.session.setPatient(null); // e.g. the server refused a stale id in tab 2
    expect(tab2.api.session.patient()).toBeNull();

    // Refresh of tab 1: same sessionStorage, a fresh module.
    vi.resetModules();
    (globalThis as any).window = tab1.window;
    const reloaded = await import("./api");
    expect(reloaded.session.patient()).toBe("pat_a");
  });

  it("works when storage is blocked (private window): the choice lasts for the page", async () => {
    vi.resetModules();
    const blocked = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); }, removeItem: () => { throw new Error("blocked"); } };
    (globalThis as any).window = { localStorage: blocked, sessionStorage: blocked, dispatchEvent: () => true };
    const api = await import("./api");
    expect(api.session.patient()).toBeNull();
    api.session.setPatient("pat_c");
    expect(api.session.patient()).toBe("pat_c");
  });
});

describe("requests carry the session headers", () => {
  it("every request says it comes from the web client (SEC-08) and never sends X-User-Id (SEC-01)", async () => {
    const tab = await openTab();
    await tab.api.post("/tasks", { title: "x" });
    const headers = sent.at(-1)!.headers;
    expect(headers.get("X-MediBytes-Client")).toBe("web");
    expect(headers.has("X-User-Id")).toBe(false);
  });

  it("a stored file is fetched with the open patient's header, not linked plainly (F-14)", async () => {
    const tab = await openTab();
    tab.api.session.setPatient("pat_b");
    const url = await tab.api.storedFileUrl("doc_1");
    expect(url).toBe("blob:local/1");
    expect(sent.at(-1)!.url).toBe("/api/documents/doc_1/file");
    expect(sent.at(-1)!.headers.get("X-Patient-Id")).toBe("pat_b");
  });

  it("a 401 outside sign-in tells the shell the session has ended", async () => {
    const tab = await openTab();
    const ended: Event[] = [];
    tab.window.addEventListener(tab.api.SIGNED_OUT_EVENT, (e: Event) => ended.push(e));
    await expect(tab.api.get("/expired")).rejects.toMatchObject({ status: 401 });
    expect(ended).toHaveLength(1);
  });
});
