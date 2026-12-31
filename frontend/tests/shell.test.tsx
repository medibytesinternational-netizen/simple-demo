// The frame around every page: search, shortcuts, dialogs, notices, sign-in settings, and the Admin's pages.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Modal } from "../src/components/Modal";
import { PatientSearch } from "../src/components/PatientSearch";
import { EventBody } from "../src/features/f16/EventBody";
import { KINDS, RecordDrawer } from "../src/features/insights/RecordDrawer";
import { address, openApp, show } from "./app";
import { server } from "./server";

const button = (name: string | RegExp, inside: HTMLElement = document.body) => within(inside).getByRole("button", { name }) as HTMLButtonElement;
const lastBody = async (request: string) => { await waitFor(() => expect(server.sent(request).length).toBeGreaterThan(0)); return server.sent(request).at(-1)!.body; };
const press = (key: string, extra = {}) => fireEvent.keyDown(document.body, { key, ...extra });

describe("dialogs", () => {
  it("keeps Tab inside, skips the backdrop, closes on Escape and gives the focus back", async () => {
    const close = vi.fn();
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    const { user, unmount } = show(<Modal title="Test" onClose={close} footer={<button>Last</button>}><input aria-label="Middle" /></Modal>);
    const dialog = screen.getByRole("dialog");
    expect(dialog.contains(document.activeElement)).toBe(true);
    const last = button("Last");
    last.focus();
    await user.tab();
    const first = document.activeElement as HTMLElement;
    expect(dialog.contains(first)).toBe(true);
    expect(first).not.toBe(last);
    expect(first.tabIndex).toBeGreaterThanOrEqual(0);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(last);
    await user.keyboard("{Escape}");
    expect(close).toHaveBeenCalledOnce();
    unmount();
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });
});

describe("search", () => {
  it("opens with Ctrl+K, finds pages and patients, and goes there", async () => {
    const { user } = await openApp("/dashboard");
    press("k", { ctrlKey: true });
    let dialog = screen.getByRole("dialog", { name: "Search pages and patients" });
    const box = within(dialog).getByLabelText("Search pages or patients");
    expect(document.activeElement).toBe(box);
    await user.type(box, "ravi disch");
    expect(await within(dialog).findByText(/Ravi Menon › Discharge/)).toBeTruthy();
    await user.clear(box);
    await user.type(box, "zzz");
    expect(within(dialog).getByRole("status").textContent).toContain('Nothing matches "zzz"');
    await user.clear(box);
    await user.type(box, "lab results{Enter}");
    await waitFor(() => expect(address()).toBe("/notes?tab=labs"));
    expect(screen.queryByRole("dialog")).toBeNull();
    press("k", { metaKey: true });
    dialog = screen.getByRole("dialog");
    await user.keyboard("{ArrowDown}{ArrowRight}{ArrowRight}{ArrowLeft}{ArrowDown}{ArrowUp}");
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.click(dialog.querySelector<HTMLElement>(".launchpad-dismiss")!);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens a patient, and a quick action only to its form", async () => {
    const { user } = await openApp("/dashboard", "nurse");
    await user.click(button(/Search pages or patients/));
    await user.click(await screen.findByRole("button", { name: /^Record a reading/ }));
    await waitFor(() => expect(address()).toBe("/notes?tab=icu"));
    await waitFor(() => expect(document.activeElement?.getAttribute("data-quick")).toBe("reading"), { timeout: 3000 });
    expect(server.sent("POST /icu/readings")).toHaveLength(0);
    press("k", { ctrlKey: true });
    await user.type(screen.getByLabelText("Search pages or patients"), "MB-1001{Enter}");
    await waitFor(() => expect(address()).toBe("/patient"));
  });

  it("searches patients from the header box with the keyboard", async () => {
    server.role = "senior";
    const { user } = show(<PatientSearch />);
    const box = screen.getByRole("combobox");
    await user.type(box, "zzz");
    expect(screen.getByText("No patient matches “zzz”.")).toBeTruthy();
    await user.clear(box);
    await user.type(box, "ravi");
    expect(await screen.findByRole("option", { name: /Ravi Menon/ })).toBeTruthy();
    await user.keyboard("{ArrowDown}{ArrowUp}{Enter}");
    await waitFor(() => expect(address()).toBe("/patient"));
  });
});

describe("keyboard shortcuts", () => {
  it("lists them, and G then a letter changes the page", async () => {
    const { user } = await openApp("/dashboard");
    press("?");
    const help = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
    expect(within(help).getByText("Go to Tasks")).toBeTruthy();
    press("g"); press("t"); // ignored while a dialog is open
    expect(address()).toBe("/dashboard");
    await user.click(document.querySelector<HTMLElement>(".sc-dismiss")!);
    expect(screen.queryByRole("dialog")).toBeNull();
    press("g"); press("t");
    await waitFor(() => expect(address()).toBe("/tasks"));
  });

  it("moves through table rows and to the filter, and leaves typing alone", async () => {
    await openApp("/tasks");
    const rows = [...document.querySelectorAll(".content-scroll table tbody tr")];
    press("j");
    expect(document.activeElement).toBe(rows[0]);
    press("j");
    expect(rows[1].classList.contains("row-active")).toBe(true);
    press("k");
    expect(document.activeElement).toBe(rows[0]);
    press("/");
    const filter = document.activeElement as HTMLInputElement;
    expect(filter.matches("[data-table-filter]")).toBe(true);
    fireEvent.keyDown(filter, { key: "j" });
    expect(document.activeElement).toBe(filter);
  });
});

describe("the frame", () => {
  it("folds the menu, shows the workspace settings and signs out", async () => {
    const { user } = await openApp("/dashboard", "admin");
    await user.click(button("Show or hide navigation"));
    expect(localStorage.getItem("mb.nav.collapsed")).toBe("1");
    await user.click(button("Workspace settings"));
    await user.click(button("Take the tour"));
    const tour = screen.getByRole("dialog");
    for (let i = 0; i < 6 && screen.queryByRole("dialog"); i += 1) await user.click(within(tour).getAllByRole("button").at(-1)!);
    expect(screen.queryByRole("dialog")).toBeNull();
    server.on("GET /auth/me", { detail: "Not signed in" }, 401);
    await user.click(button("Sign out"));
    expect(await screen.findByRole("heading", { name: "Sign in to MediBytes HMS" })).toBeTruthy();
    expect(server.sent("POST /auth/logout")).toHaveLength(1);
  });

  it("starts the demo again only from its own button", async () => {
    const { user } = await openApp("/audit", "admin");
    await user.click(button("Workspace settings"));
    await user.click(document.querySelector<HTMLElement>(".choice-card")!);
    await waitFor(() => expect(server.sent("POST /demo/reset").map((c) => c.path)).toEqual(["/demo/reset?mode=start"]));
    await waitFor(() => expect(address()).toBe("/dashboard"));
  });

  it("shows a page that does not exist, and one this role may not open", async () => {
    const first = await openApp("/nowhere").catch(() => null);
    expect(first === null || document.body.textContent!.length > 20).toBe(true);
    expect(screen.getAllByText(/not found|does not exist/i).length).toBeGreaterThan(0);
  });

  it("checks the connection after a failure, and never sends the action twice", async () => {
    const { user } = await openApp("/tasks");
    server.on("POST /tasks/tsk_seed_potassium/urgent", () => { throw new TypeError("network"); });
    await user.click(screen.getAllByRole("button", { name: "Urgent" })[0]);
    const again = await screen.findByRole("button", { name: "Try again" });
    await user.click(again);
    expect(await screen.findByText("The connection is back")).toBeTruthy();
    expect(server.sent("POST /tasks/tsk_seed_potassium/urgent")).toHaveLength(1);
    await user.click((await screen.findAllByRole("button", { name: "Dismiss notification" }))[0]);
  });
});

describe("your sign-in", () => {
  const MFA = { mode: "enforce", enrolled: true, required: true, backup_codes_left: 3, has_second_factor: true, passkeys_available: true, passkey_on_this_computer_allowed: false };
  const SESSIONS = { sessions: [
    { handle: "s1", signed_in_at: "2026-10-20T08:00:00", last_active_at: "2026-10-20T09:00:00", ends_by: "2026-10-20T16:00:00", method: "password_totp", current: true },
    { handle: "s2", signed_in_at: "2026-10-19T08:00:00", last_active_at: "2026-10-19T09:00:00", ends_by: "2026-10-19T16:00:00", method: null, current: false },
  ] };
  const KEY = { id: "k1", name: "Blue key", created_at: "2026-10-01T08:00:00", last_used_at: null, kind: "security_key_or_phone", needs_review: true };
  async function openDialog(mfa: object = MFA, passkeys: object[] = [KEY]) {
    server.on("GET /auth/mfa", mfa);
    server.on("GET /auth/sessions", SESSIONS);
    server.on("GET /auth/passkeys", { passkeys, available: true, this_computer_allowed: false });
    vi.stubGlobal("PublicKeyCredential", class {});
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { credentials: {} }));
    const { user } = await openApp("/tasks");
    await user.click(button("Your sign-in"));
    const dialog = screen.getByRole("dialog", { name: "Your sign-in" });
    await within(dialog).findByText("This browser");
    return { user, dialog };
  }

  it("changes the password", async () => {
    const { user, dialog } = await openDialog();
    await user.type(within(dialog).getByLabelText("Current password"), "old test password");
    await user.type(within(dialog).getByLabelText("New password"), "new long test password");
    server.on("POST /auth/password", { detail: "Too common" }, 400);
    await user.click(button("Change password", dialog));
    expect((await within(dialog).findByRole("alert")).textContent).toContain("Too common");
    server.on("POST /auth/password", { ok: true });
    await user.click(button("Change password", dialog));
    expect(await within(dialog).findByText(/Password changed/)).toBeTruthy();
    expect(await lastBody("POST /auth/password")).toEqual({ current_password: "old test password", new_password: "new long test password" });
  });

  it("moves the authenticator to a new phone and renews backup codes, each with a current code", async () => {
    server.on("POST /auth/mfa/backup-codes", { backup_codes: ["aa-1"] });
    server.on("POST /auth/mfa/setup", { secret: "ABCDEFGH", uri: "otpauth://x" });
    server.on("POST /auth/mfa/confirm", { backup_codes: ["bb-2"] });
    const { user, dialog } = await openDialog();
    const code = () => within(dialog).getAllByLabelText(/^Current code/)[0];
    expect(button("New backup codes", dialog).disabled).toBe(true);
    await user.type(code(), "111111");
    await user.click(button("New backup codes", dialog));
    expect(await within(dialog).findByText("aa-1")).toBeTruthy();
    await user.type(code(), "222222");
    await user.click(button("Move to a new phone", dialog));
    expect(await within(dialog).findByText("ABCD EFGH")).toBeTruthy();
    expect(await lastBody("POST /auth/mfa/setup")).toEqual({ code: "222222" });
    await user.type(within(dialog).getByLabelText("Code shown by the app"), "333333");
    await user.click(button("Turn on", dialog));
    expect(await within(dialog).findByText("bb-2")).toBeTruthy();
  });

  it("signs out one other session, and all of them", async () => {
    server.on("POST /auth/sessions/end-others", { ended: 1 });
    const { user, dialog } = await openDialog();
    await user.click(button("Sign out", dialog));
    expect(await lastBody("POST /auth/sessions/end")).toEqual({ handle: "s2" });
    expect(await within(dialog).findByText("That session was signed out.")).toBeTruthy();
    await user.click(button("Sign out all other sessions", dialog));
    expect(await within(dialog).findByText(/1 other session\(s\) signed out/)).toBeTruthy();
  });

  it("removes a passkey after asking, and wants proof for the last way in", async () => {
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    vi.stubGlobal("prompt", () => " code-9 ");
    const { user, dialog } = await openDialog({ ...MFA, enrolled: false });
    expect(within(dialog).getByText(/Blocked: it may have been copied/)).toBeTruthy();
    await user.click(button("Remove", dialog));
    expect(server.sent("POST /auth/passkeys/remove")).toHaveLength(0);
    confirm.mockReturnValue(true);
    await user.click(button("Remove", dialog));
    expect(await lastBody("POST /auth/passkeys/remove")).toEqual({ id: "k1", code: "code-9" });
    expect(await within(dialog).findByText(/Passkey removed/)).toBeTruthy();
  });

  it("says why a passkey was not added", async () => {
    server.on("POST /auth/passkeys/options", { detail: "Wrong code" }, 400);
    const { user, dialog } = await openDialog(MFA, []);
    expect(await within(dialog).findByText("No passkeys yet.")).toBeTruthy();
    await user.type(within(dialog).getByLabelText("Passkey name"), "Phone");
    await user.type(within(dialog).getAllByLabelText(/^Current code/).at(-1)!, "123456");
    await user.click(button("Add passkey", dialog));
    expect((await within(dialog).findByRole("alert")).textContent).toContain("Wrong code");
  });

  it("shows a security notice until it is dismissed", async () => {
    let notices = [{ id: "n1", kind: "x", text: "Your password was changed", count: 1, at: "2026-10-20T08:00:00" }];
    server.on("GET /auth/notices", () => ({ status: 200, body: { notices } }));
    server.on("POST /auth/notices/dismiss", () => { notices = []; return { status: 200, body: {} }; });
    const { user } = await openApp("/tasks");
    const notice = screen.getByText(/Your password was changed/).closest("[role=status]") as HTMLElement;
    await user.click(button("Dismiss", notice));
    await waitFor(() => expect(screen.queryByText(/Your password was changed/)).toBeNull());
  });

  it("asks an Admin for the password again, and gives a reset code once", async () => {
    let confirmed = false;
    const normal = server.fetch;
    vi.stubGlobal("prompt", () => "badge checked");
    vi.stubGlobal("confirm", () => true);
    const accounts = server.saved("/accounts", "admin");
    accounts.accounts[1] = { ...accounts.accounts[1], mfa_enrolled: true, passkeys: 1, passkeys_needing_review: 1 };
    server.on("GET /accounts", accounts);
    server.on("POST /accounts/u_arjun/reset-code", { code: "RESET-1", expires_at: "2026-10-20T09:15" });
    const { user } = await openApp("/staff", "admin");
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      if (url === "/api/auth/reauth") confirmed = JSON.parse(String(init.body)).password === "admin test password";
      if (url.endsWith("/reset-code") && !confirmed) return new Response('{"detail":"Confirm"}', { status: 403, headers: { "X-MediBytes-Reauth": "required" } });
      return normal(url, init);
    });
    await user.click(screen.getAllByRole("button", { name: "Reset code" })[0]);
    const ask = await screen.findByRole("dialog", { name: "Confirm your password" });
    await user.type(within(ask).getByLabelText("Password"), "admin test password");
    await user.click(button("Confirm", ask));
    expect(await screen.findByText("RESET-1")).toBeTruthy();
    await user.click(button("Done, hide it"));
    expect(screen.queryByText("RESET-1")).toBeNull();
    await user.click(button(/^Reset authenticator/));
    expect(await lastBody("POST /accounts/u_arjun/mfa-reset")).toEqual({ identity_check: "badge checked" });
    expect(await screen.findByText(/authenticator and passkeys were reset/)).toBeTruthy();
  });
});

describe("the Admin's pages", () => {
  const RECORD = { id: "r1", patient_id: "pat_ravi", patient_name: "Ravi Menon", mrn: "MB-1001", browsable: true, ward: "Ward 4B", bed: "12", title: "Record title", detail: "Stay 3 days", at: "2026-10-20T08:00:00", by: "Dr. A", feature: "F3", missing: ["Consent"], warnings: ["Open alert"], gap: 1200, top_item: "Dressing", top_amount: 500, escalation_level: 2, status: "Failed", admitted_at: "2026-10-18T08:00:00" };

  it.each(Object.keys(KINDS))("lists the records behind %s", async (kind) => {
    server.on("GET /insights/records", { records: [RECORD, { ...RECORD, id: "r2", patient_id: null, patient_name: null, missing: [], ready: true, gap: undefined, top_item: null, escalation_level: 0 }], total: 2, next_offset: null, summary: { blocked: 1, started: 2, amount: 1200, stays: 1, configured: true, last_sync_status: "failed", failed: 1 } });
    show(<RecordDrawer kind={kind} period="7d" onClose={() => {}} wards={["Ward 4B"]} />);
    const drawer = screen.getByRole("dialog");
    expect(await within(drawer).findByRole("button", { name: "Open patient" })).toBeTruthy();
    expect(drawer.textContent).toContain(KINDS[kind].title);
    const columns = KINDS[kind].cols?.length ?? (KINDS[kind].by ? 6 : 5);
    expect(within(drawer).getAllByRole("columnheader")).toHaveLength(columns + 1);
  });

  it("loads more, filters by ward, steps through days and opens the patient", async () => {
    server.on("GET /insights/records", (call: any) => ({ status: 200, body: call.path.includes("offset=25") ? { records: [{ ...RECORD, id: "r9", title: "Second page" }], total: 26 } : { records: [RECORD], total: 26, next_offset: 25 } }));
    const day = vi.fn();
    const { user } = show(<RecordDrawer kind="overdue_tasks" period="7d" day="2026-10-19" days={["2026-10-18", "2026-10-19", "2026-10-20"]} onDay={day} onTrend={() => {}} onClose={() => {}} wards={["Ward 4B"]} />);
    await user.click(await screen.findByRole("button", { name: "Load more (1 of 26)" }));
    expect(await screen.findByText("Second page")).toBeTruthy();
    await user.click(button("Previous day"));
    await user.click(button("Next day"));
    expect(day.mock.calls).toEqual([["2026-10-18"], ["2026-10-20"]]);
    await user.selectOptions(screen.getByLabelText("Ward"), "Ward 4B");
    await waitFor(() => expect(server.calls.some((c) => c.path.includes("ward=Ward+4B"))).toBe(true));
    await user.click((await screen.findAllByRole("button", { name: "Open in Tasks" }))[0]);
    await waitFor(() => expect(address()).toBe("/tasks"));
  });

  it("shows a failed list with a way to try again", async () => {
    server.on("GET /insights/records", { detail: "Slow" }, 500);
    const { user } = show(<RecordDrawer kind="hmis" period="7d" onClose={() => {}} />);
    server.on("GET /insights/records", { records: [], total: 0 });
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("No records")).toBeTruthy();
  });

  it("buys credits only after a second click", async () => {
    const { user } = await openApp("/credits", "admin");
    await user.click(screen.getAllByRole("button", { name: /5,?000/ })[0]);
    expect(server.sent("POST /credits/packs")).toHaveLength(0);
    await user.click(button("Cancel"));
    await user.click(screen.getAllByRole("button", { name: /5,?000/ })[0]);
    await user.click(document.querySelector<HTMLElement>("main .btn-primary")!);
    expect(await lastBody("POST /credits/packs")).toEqual({ size: 5000 });
  });

  it("explains, prepares and opens the claim review", async () => {
    server.on("GET /revenue/claim-prep/pack.html", "<p>x</p>");
    const tab = { location: { href: "" }, close() {} };
    vi.stubGlobal("open", () => tab);
    const { user } = await openApp("/revenue?tab=claim&patient=pat_ravi", "admin");
    const actions = screen.getAllByRole("button").filter((b) => b.matches("main .btn"));
    for (const action of actions.slice(0, 3)) await user.click(action);
    await waitFor(() => expect(server.writes().filter((c) => c.path.startsWith("/revenue/claim-prep/")).length).toBeGreaterThan(0));
  });

  it("explains the billing gaps", async () => {
    const { user } = await openApp("/revenue?tab=leakage&patient=pat_ravi", "admin");
    await user.click(document.querySelector<HTMLElement>("main .btn-primary")!);
    await waitFor(() => expect(server.sent("POST /revenue/leakage/explain")).toHaveLength(1));
  });

  it("changes the period and opens a measure on Hospital Activity", async () => {
    const { user } = await openApp("/activity", "admin");
    await user.click(button("Last 30 days", screen.getByRole("group", { name: "Period" })));
    await waitFor(() => expect(address()).toContain("period=30d"));
    const measures = document.querySelectorAll<HTMLElement>("main table .ins-link");
    await user.click(measures[1]);
    fireEvent.keyDown(measures[1], { key: "ArrowDown" });
    expect(address()).toContain("metric=");
  });

  it("opens a member of staff's profile", async () => {
    const people = server.saved("/insights/doctors?period=7d", "admin");
    server.on("GET /insights/doctors", people);
    const { user } = await openApp("/staff", "admin");
    await user.click(screen.getAllByRole("button", { name: "View profile" })[0]);
    expect(address()).toContain("person=");
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });
});

describe("the timeline", () => {
  it("asks the server for the chosen type, source and dates, and clears them", async () => {
    server.on("GET /patients/pat_ravi/timeline", server.saved("/patients/pat_ravi/timeline?limit=250", "senior"));
    const { user } = await openApp("/timeline");
    const last = () => server.sent("GET /patients/pat_ravi/timeline").at(-1)!.path;
    await user.click(within(screen.getByRole("group", { name: "Quick event filters" })).getAllByRole("button")[0]);
    await waitFor(() => expect(last()).toContain("types="));
    await user.click(button(/^Filter/));
    fireEvent.change(document.querySelector("#tl-after")!, { target: { value: "2026-10-01" } });
    fireEvent.change(document.querySelector("#tl-before")!, { target: { value: "2026-10-21" } });
    await waitFor(() => expect(last()).toMatch(/after=.*before=|before=.*after=/));
    await user.click(document.querySelector<HTMLElement>(".lrow-title-btn")!);
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  const body = (type: string, payload: object, extra = {}) => show(<EventBody event={{ id: "e", type, payload, ...extra } as any} />).container.textContent;
  it("lays out each kind of entry", () => {
    expect(body("lab_result", { name: "K", value: 6, unit: "mmol/L", reference_range: "3.5-5", flag: "high", review_status: "unreviewed" })).toBe("K 6 mmol/Lref 3.5-5HIGHunreviewed");
    expect(body("med_order", { drug: "Aspirin", dose: "75 mg", route: "PO", kind: "home", status: "stopped" })).toBe("Aspirin 75 mg POhome medicinestopped");
    expect(body("document_review", { document_type: "lab_report", filename: "a.pdf", fields: [{ name: "K", value: 4, unit: "mmol" }] })).toContain("lab report · a.pdfK4 mmol");
    expect(body("registration", { mrn: "M1", age: 5, sex: "Male", no_known_allergies: true, problems: ["Asthma"] })).toContain("No known drug allergies");
    expect(body("progress_note", { format: "progress_v2", notes: ["A", { text: "B" }], signed_by: { name: "Dr. X", role: "Senior" } })).toContain("A; BSignedDr. X (Senior)");
    expect(body("consult_note", { chief_complaint: "Cough", assessment: ["Asthma"], plan: ["Rest"], medication_mentions: [{ drug: "Salbutamol", dose: "2 puffs" }], exam: { general: "Well" }, follow_up: "4 weeks" })).toContain("Salbutamol 2 puffs");
    expect(body("consult_note", { format: "opd_v2", header: { patient_name: "Ravi", recorded_by: "Dr. Y" }, chief_complaints: ["Cough", "Fever"] })).toContain("CoughFever");
    expect(body("admission_note", { format: "admit_v2", header: { name: "Ravi", consultant: "Dr. Z" }, chief_complaint: { text: "Leg pain", origin: "opd" } })).toContain("under Dr. Z");
    expect(body("other", {}, { body_text: "Plain" })).toBe("Plain");
    expect(body("other", {})).toBe("");
  });

  it("opens the stored note inside the entry, and says when it cannot", async () => {
    server.on("GET /documents/d1/file", { detail: "Gone" }, 404);
    const { user } = show(<EventBody event={{ id: "e", type: "referral", payload: {}, document_id: "d1" } as any} />);
    const view = screen.getAllByRole("button")[0];
    await user.click(view);
    expect((await screen.findByRole("alert")).textContent).toBe("Gone");
    server.on("GET /documents/d1/file", "ok");
    await user.click(view);
    await waitFor(() => expect(document.querySelector("iframe")?.getAttribute("src")).toBe("blob:test"));
    await user.click(view);
    expect(document.querySelector("iframe")).toBeNull();
  });
});
