// Tasks, alerts, medicines, labs, notes and discharge: what each button sends, and what stays locked.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { openApp } from "./app";
import { server, type Role } from "./server";

const button = (name: string | RegExp, inside: HTMLElement = document.body) => within(inside).getByRole("button", { name }) as HTMLButtonElement;
const row = (text: string | RegExp) => screen.getAllByText(text).map((el) => el.closest("tr")).find(Boolean) as HTMLElement;
const card = (text: string | RegExp, selector: string) => screen.getAllByText(text).map((el) => el.closest(selector)).find(Boolean) as HTMLElement;
const lastBody = async (request: string) => { await waitFor(() => expect(server.sent(request).length).toBeGreaterThan(0)); return server.sent(request).at(-1)!.body; };
const DRAFT = (feature: string, role: Role = "senior") => server.saved(`/drafts?feature=${feature}&limit=1`, role).drafts[0];

describe("tasks", () => {
  it("assigns a task to the chosen person", async () => {
    const { user } = await openApp("/tasks");
    expect(button("Assign task").disabled).toBe(true);
    await user.type(screen.getByLabelText(/^Task/, { selector: "form input" }), "Repeat potassium");
    await user.type(screen.getByLabelText(/^Detail/, { selector: "form input" }), "Before noon");
    await user.selectOptions(screen.getByLabelText("Assign to"), "Nurse: Nurse Anita Rao");
    await user.selectOptions(screen.getByLabelText("Type", { selector: ".gf select" }), "Lab report");
    await user.click(screen.getByLabelText("Urgent"));
    fireEvent.change(screen.getByLabelText("Due in (hrs)"), { target: { value: "2" } });
    await user.click(button("Assign task"));
    expect(await lastBody("POST /tasks")).toEqual({
      // AZ-10: the person is sent by staff id; the server takes the name and role from its directory
      title: "Repeat potassium", detail: "Before noon", assignee_user_id: "u_anita", category: "lab", priority: "urgent", due_in_hours: 2,
    });
    expect(await screen.findByText("Task assigned")).toBeTruthy();
    await waitFor(() => expect(screen.getByLabelText(/^Task/, { selector: "form input" })).toHaveProperty("value", ""));
  });

  it("puts the cursor in the reason and sends an escalation only with a real one", async () => {
    const { user } = await openApp("/tasks");
    await user.click(button("Escalate", row("Check potassium and renal function")));
    const reason = screen.getByLabelText("Why does this need escalating?", { selector: "input" });
    expect(document.activeElement).toBe(reason);
    await user.type(reason, "late");
    const send = button("Escalate", reason.closest(".reason-form") as HTMLElement);
    expect(send.disabled).toBe(true);
    await user.type(reason, " and potassium is rising ");
    await user.click(send);
    expect(await lastBody("POST /tasks/tsk_seed_potassium/escalate")).toEqual({ reason: "late and potassium is rising" });
    await waitFor(() => expect(screen.queryByLabelText("Why does this need escalating?")).toBeNull());
  });

  it("closes the reason on Cancel, marks urgent, accepts, and shows a refusal", async () => {
    const { user } = await openApp("/tasks");
    await user.click(button("Escalate", row("Check potassium and renal function")));
    await user.click(button("Cancel"));
    expect(screen.queryByLabelText("Why does this need escalating?")).toBeNull();
    await user.click(button("Urgent", row("Check potassium and renal function")));
    await lastBody("POST /tasks/tsk_seed_potassium/urgent");
    server.on("PATCH /tasks/tsk_seed_followup", { detail: "Someone else accepted it" }, 409);
    await user.click(button("Accept", row(/Book medical outpatient/)));
    expect((await screen.findAllByText(/Someone else accepted it/)).length).toBeGreaterThan(0);
  });

  it("filters by the counters, the view and the staff group, and sorts", async () => {
    const { user } = await openApp("/tasks");
    const titles = () => [...document.querySelectorAll(".tk-title")].map((el) => el.textContent);
    expect(titles()[0]).toBe("Stop metformin and document the rationale"); // overdue first
    await user.click(button(/Overdue$/));
    expect(titles()).toEqual(["Stop metformin and document the rationale"]);
    await user.click(button(/Open$/));
    await user.click(button(/^Task/, screen.getByRole("columnheader", { name: /^Task/ })));
    expect(titles()).toEqual([...titles()].sort());
    await user.selectOptions(screen.getByLabelText("SHOW"), "Senior doctors");
    expect(titles()).toEqual([]);
    await user.selectOptions(screen.getByLabelText("SHOW"), "All staff");
    await user.click(screen.getByRole("tab", { name: "Completed" }));
    expect(titles()).toEqual(["Continue IV flucloxacillin and review the leg tomorrow"]);
  });

  it("lets a nurse acknowledge, start and complete their own task, and not create one", async () => {
    const tasks = server.saved("/tasks", "nurse").tasks;
    server.on("GET /tasks", () => ({ status: 200, body: { tasks } }));
    server.on("POST /tasks/tsk_seed_potassium/acknowledge", () => { tasks[1].status = "acknowledged"; return { status: 200, body: {} }; });
    server.on("PATCH /tasks/tsk_seed_potassium", (call) => { tasks[1].status = call.body.status; return { status: 200, body: {} }; });
    const { user } = await openApp("/tasks", "nurse");
    expect(screen.queryByRole("button", { name: "Assign task" })).toBeNull();
    const mine = () => row("Check potassium and renal function");
    await user.click(button("Acknowledge", mine()));
    await waitFor(() => button("Start", mine()));
    await user.click(button("Start", mine()));
    expect(await lastBody("PATCH /tasks/tsk_seed_potassium")).toEqual({ status: "in_progress" });
    await waitFor(() => expect(within(mine()).queryByRole("button", { name: "Start" })).toBeNull());
    await user.click(button("Complete", mine()));
    await waitFor(() => expect(server.sent("PATCH /tasks/tsk_seed_potassium")).toHaveLength(2));
    expect(await lastBody("PATCH /tasks/tsk_seed_potassium")).toEqual({ status: "completed" });
  });
});

describe("alerts", () => {
  it("acknowledges an alert and dismisses one only with a category and a reason", async () => {
    const { user } = await openApp("/safety?tab=alerts");
    await user.click(button("Show full cards"));
    const alert = card(/Interacting pair active/, "article.alert-card");
    await user.click(button(/Acknowledge/, alert));
    await lastBody(`POST /alerts/${server.saved("/alerts").alerts.find((a: any) => /Interacting/.test(a.title)).id}/acknowledge`);
    await user.click(button(/Dismiss/, card(/Interacting pair active/, "article.alert-card")));
    const dialog = screen.getByRole("dialog");
    const confirm = within(dialog).getAllByRole("button").at(-1) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    await user.selectOptions(within(dialog).getByRole("combobox"), (within(dialog).getAllByRole("option")[1] as HTMLOptionElement).value);
    await user.type(within(dialog).getByRole("textbox"), "Reviewed with the pharmacist");
    await user.click(confirm);
    await waitFor(() => expect(server.writes().at(-1)!.path).toMatch(/\/dismiss$/));
    expect(server.writes().find((c) => /dismiss$/.test(c.path))!.body.reason).toBe("Reviewed with the pharmacist");
  });

  it("shows only the chosen severity, and a compact list", async () => {
    const { user } = await openApp("/safety?tab=alerts");
    const shown = () => document.querySelectorAll("article.alert-card").length;
    const all = shown();
    await user.click(button(/^\d+ Critical$/));
    const critical = shown();
    await user.click(button(/^\d+ Warning$/));
    expect(critical + shown()).toBe(all);
    await user.click(document.querySelector<HTMLElement>(".alert-line")!);
    expect(document.querySelector(".alert-line")!.getAttribute("aria-expanded")).toBe("true");
    await user.click(button("Show full cards"));
    expect(document.querySelector(".alert-line")).toBeNull();
  });
});

describe("medicines", () => {
  it("orders a medicine from fields a screen reader can name", async () => {
    server.on("POST /medications/orders", { new_alerts: [{ id: "a1", rule_id: "R1", title: "Allergy conflict", explanation: "Penicillin class" }] });
    const { user } = await openApp("/safety?tab=meds");
    const panel = card("Order a medicine", "section, .panel");
    const field = (name: string) => within(panel).getByLabelText(name);
    await user.selectOptions(field("Action"), "change");
    await user.type(field("Medicine"), "Amoxicillin");
    await user.type(field("Dose"), "500 mg");
    await user.type(field("Route"), "PO");
    await user.type(field("Frequency"), "TDS");
    await user.type(field("Indication"), "Cellulitis");
    expect(button("Place order").disabled).toBe(true);
    await user.type(field("Reason"), "Step down from IV treatment");
    await user.click(button("Place order"));
    expect(await lastBody("POST /medications/orders")).toEqual({
      action: "change", drug: "Amoxicillin", reason: "Step down from IV treatment", dose: "500 mg", route: "PO", frequency: "TDS", indication: "Cellulitis",
    });
    expect(await screen.findByText("Penicillin class")).toBeTruthy();
    await user.selectOptions(field("Action"), "stop");
    expect(within(panel).queryByLabelText("Dose")).toBeNull();
  });

  it("shows why an order was refused", async () => {
    server.on("POST /medications/orders", { detail: "The visit is closed" }, 409);
    const { user } = await openApp("/safety?tab=meds");
    await user.type(screen.getByLabelText("Medicine", { selector: "input" }), "Aspirin");
    await user.type(screen.getByLabelText("Reason"), "Secondary prevention");
    await user.click(button("Place order"));
    expect((await screen.findAllByText(/The visit is closed/)).length).toBeGreaterThan(0);
  });

  it("records a decision on a difference, with a named reason, and says what it proposes", async () => {
    server.on("POST /medications/reconciliation/disc_metformin/resolve", { proposed_order_change: { action: "stop", drug: "Metformin", message: "Ask a doctor to stop it" } });
    const { user } = await openApp("/safety?tab=meds");
    const panel = card("Decide differences", "section, .panel");
    const why = within(panel).getAllByLabelText("Why")[0];
    const decide = within(panel).getAllByLabelText("Decision")[0] as HTMLSelectElement;
    await user.selectOptions(decide, decide.options[1].value);
    await user.type(why, "eGFR is below 30 today");
    await user.click(within(panel).getAllByRole("button", { name: "Record decision" })[0]);
    expect(await lastBody("POST /medications/reconciliation/disc_metformin/resolve")).toEqual({ decision: decide.options[1].value, note: "eGFR is below 30 today" });
    expect(await screen.findByText("Proposed: stop Metformin")).toBeTruthy();
    await user.click(button("Dismiss", panel));
    expect(screen.queryByText("Proposed: stop Metformin")).toBeNull();
  });

  it("lets a nurse record a dose once, with the outcome", async () => {
    const { user } = await openApp("/safety?tab=meds", "nurse");
    expect(screen.queryByText("Order a medicine")).toBeNull();
    await user.click(screen.getAllByRole("button", { name: "Record a dose" })[0]);
    await user.selectOptions(screen.getByLabelText("Dose outcome"), "held");
    await user.type(screen.getByLabelText("Dose note"), "Nil by mouth{Control>}{Enter}{/Control}");
    await waitFor(() => expect(server.writes().some((c) => /administrations$/.test(c.path))).toBe(true));
    const sent = server.writes().filter((c) => /administrations$/.test(c.path));
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toMatchObject({ status: "held", note: "Nil by mouth", request_id: expect.stringMatching(/^[0-9a-f-]{36}$/) });
  });

  it("asks for the medicine review to be written", async () => {
    const { user } = await openApp("/safety?tab=meds");
    await user.click(button("Generate explanation"));
    await waitFor(() => expect(server.writes().some((c) => c.path.startsWith("/medications/reconciliation/generate"))).toBe(true));
  });
});

describe("labs and referrals", () => {
  it("marks a result reviewed", async () => {
    const { user } = await openApp("/notes?tab=labs");
    await user.click(button(/^\d+ To review$/));
    await user.click(button(/reviewed/i, row("Creatinine")));
    await lastBody("POST /labs/evt_seed_lab_creatinine/review");
    expect(server.sent("POST /labs/evt_seed_lab_creatinine/review")).toHaveLength(1);
  });

  it("fills the referral form by hand, approves it, and says if the copy cannot open", async () => {
    server.on("GET /referrals/form", { draft: { id: "r1", status: "draft_ready", content: {
      header: { name: "Ravi Menon", sex: "Male" }, referral_type: "routine", unit_chief: null, department: { text: "Nephrology" },
      salient_details: [{ text: "eGFR 22", origin: "record" }, "Swelling"], needs_review: [{ section: "Department", text: "unclear" }],
    } } });
    server.on("POST /referrals/form/r1/approve", { document_id: "doc_r" });
    server.on("GET /documents/doc_r/file", { detail: "File missing" }, 404);
    vi.stubGlobal("open", () => ({ location: {}, close() {} }));
    const { user } = await openApp("/notes?tab=referral");
    await user.click(screen.getByLabelText(/^Urgent/));
    await user.type(screen.getByLabelText(/Unit chief/), "Dr. Nair");
    await user.type(screen.getByLabelText(/Salient details/), "\nNew line");
    await user.click(button("Approve and save to timeline"));
    const { content } = await lastBody("PATCH /referrals/form/r1");
    expect(content.referral_type).toBe("urgent");
    expect(content.unit_chief).toMatchObject({ text: "Dr. Nair", human_authored: true });
    expect(content.department).toEqual({ text: "Nephrology" });
    expect(content.salient_details).toEqual([{ text: "eGFR 22", origin: "record" }, "Swelling", expect.objectContaining({ text: "New line", human_authored: true })]);
    expect((await screen.findByText(/could not be opened: File missing/)).getAttribute("role")).toBe("alert");
  });

  it("discards a referral form", async () => {
    server.on("GET /referrals/form", { draft: { id: "r1", status: "draft_ready", content: {} } });
    server.on("POST /referrals/form/r1/discard", { detail: "Already approved" }, 409);
    const { user } = await openApp("/notes?tab=referral");
    await user.click(button("Discard"));
    expect((await screen.findAllByText(/Already approved/)).length).toBeGreaterThan(0);
    expect(server.sent("PATCH /referrals/form/r1")).toHaveLength(0);
  });
});

describe("notes and their sign-off", () => {
  it("writes a draft from the conversation", async () => {
    const { user } = await openApp("/notes?tab=round");
    const text = screen.getByLabelText("Conversation or dictation");
    await user.clear(text);
    await user.type(text, "Doctor: how is the leg today?");
    await user.click(button("Generate draft"));
    expect(await lastBody("POST /notes/generate")).toMatchObject({ feature: "F3", transcript: "Doctor: how is the leg today?" });
  });

  it("records consent before a consultation note can be signed", async () => {
    const id = DRAFT("F1").id;
    let granted = false;
    server.on("GET /patients/pat_ravi/consents", () => ({ status: 200, body: { consents: granted ? [{ id: "c", consent_type: "consultation_capture", granted }] : [] } }));
    server.on("POST /patients/pat_ravi/consents", () => { granted = true; return { status: 200, body: {} }; });
    const { user } = await openApp("/notes?tab=consult");
    expect(button(/Approve & sign/).disabled).toBe(true);
    await user.click(screen.getAllByRole("button", { name: "Record consent" }).at(-1)!);
    expect(await lastBody("POST /patients/pat_ravi/consents")).toMatchObject({ consent_type: "consultation_capture", granted: true });
    await waitFor(() => expect(button(/Approve & sign/).disabled).toBe(false));
    await user.click(button(/Approve & sign/));
    await lastBody(`POST /drafts/${id}/approve`);
  });

  it("edits a report heading by heading, and marks only the changed one as typed", async () => {
    const draft = DRAFT("F1");
    const { user } = await openApp("/notes?tab=consult");
    await user.click(button("Edit"));
    const box = [...document.querySelectorAll<HTMLTextAreaElement>(".opd-editor textarea")];
    fireEvent.change(box[1], { target: { value: "Changed by the doctor" } });
    await user.click(button("Save changes"));
    const { content } = await lastBody(`PATCH /drafts/${draft.id}`);
    const changed = Object.keys(content).filter((key) => key !== "not_documented" && JSON.stringify(content[key]) !== JSON.stringify(draft.content[key]));
    expect(changed).toHaveLength(1);
    expect(JSON.stringify(content[changed[0]])).toContain('"text":"Changed by the doctor"');
    expect(JSON.stringify(content[changed[0]])).toContain('"human_authored":true');
  });

  it("verifies an allergy, by a person, before admission is signed", async () => {
    const draft = DRAFT("F2");
    server.on("GET /drafts?feature=F2&limit=1", () => ({ status: 200, body: { drafts: [draft] } }));
    server.on(`POST /drafts/${draft.id}/verify-allergy`, () => { draft.content = { ...draft.content, allergies_to_verify: [{ ...draft.content.allergies_to_verify[0], verified: true }] }; return { status: 200, body: {} }; });
    const { user } = await openApp("/notes?tab=admission");
    const sign = () => button(/Approve & sign/);
    expect(sign().disabled).toBe(true);
    await user.click(button("Verify"));
    expect((await lastBody(`POST /drafts/${draft.id}/verify-allergy`)).substance).toBe("Penicillin");
    await waitFor(() => expect(sign().disabled).toBe(false));
  });

  it("edits, picks and assigns the tasks a round proposes", async () => {
    const draft = DRAFT("F3");
    const { user } = await openApp("/notes?tab=round");
    fireEvent.change(screen.getByLabelText("Task 1 action"), { target: { value: "Recheck potassium" } });
    fireEvent.change(screen.getByLabelText("Task 1 details"), { target: { value: "At six" } });
    await user.selectOptions(screen.getByLabelText("Task 1 assignee role"), "nurse");
    await user.click(button("Critical", screen.getByLabelText("Task 1 action").closest(".lrow") as HTMLElement));
    await user.click(button(/Approve & sign/));
    const { content } = await lastBody(`PATCH /drafts/${draft.id}`);
    expect(content.proposed_tasks[0]).toMatchObject({ title: "Recheck potassium", detail: "At six", assignee_role: "nurse", priority: "critical" });
    expect(content.proposed_tasks[1]).toEqual(draft.content.proposed_tasks[1]);
    await lastBody(`POST /drafts/${draft.id}/approve`);
  });

  it("assigns the picked tasks of a signed round", async () => {
    const draft = { ...DRAFT("F3"), status: "approved", approved_by: "Dr. Arjun Rao", committed_event_id: "evt_1" };
    server.on("GET /drafts?feature=F3&limit=1", { drafts: [draft] });
    const { user } = await openApp("/notes?tab=round");
    const boxes = screen.getAllByRole("checkbox", { name: /^Select task/ }) as HTMLInputElement[];
    for (const box of boxes) if (box.checked) await user.click(box);
    await user.click(boxes[1]);
    await user.click(button(/selected/i));
    expect((await lastBody(`POST /drafts/${draft.id}/accept-tasks`)).indices).toEqual([1]);
  });

  it("keeps examination and plan for the clinician to write", async () => {
    const draft = DRAFT("F4");
    server.on("GET /drafts?feature=F4&limit=20", { drafts: [{ ...draft, content: { ...draft.content, format: "progress_v2", notes: ["Afebrile"] } }] });
    const { user } = await openApp("/notes?tab=progress");
    expect(screen.getByText("Waiting for your approval")).toBeTruthy();
    await user.click(button(/Approve & sign/));
    await lastBody(`POST /drafts/${draft.id}/approve`);
  });

  it("rejects a draft only with a reason", async () => {
    const draft = DRAFT("F3");
    const { user } = await openApp("/notes?tab=round");
    await user.click(button(/^Reject/));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByRole("textbox"), "Wrong patient was dictated");
    await user.click(within(dialog).getAllByRole("button").at(-1)!);
    expect((await lastBody(`POST /drafts/${draft.id}/reject`)).reason).toBe("Wrong patient was dictated");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("checks the text of an advanced edit before sending it", async () => {
    const draft = DRAFT("F3");
    const { user } = await openApp("/notes?tab=round");
    await user.click(button("Edit draft (advanced)"));
    const box = screen.getByLabelText("Draft content (JSON)");
    fireEvent.change(box, { target: { value: "{broken" } });
    await user.click(button("Save edits"));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(server.writes("PATCH")).toHaveLength(0);
    fireEvent.change(box, { target: { value: '{"a":1}' } });
    await user.click(button("Save edits"));
    expect((await lastBody(`PATCH /drafts/${draft.id}`)).content).toEqual({ a: 1 });
  });

  it.each(["F1", "F2", "F3", "F4", "F6", "F9", "F10", "F11"])("shows a signed and a rejected %s draft as closed", async (feature) => {
    const { DraftReview } = await import("../src/components/DraftReview");
    const { show } = await import("./app");
    const draft = DRAFT(feature);
    const { unmount } = show(<DraftReview draft={{ ...draft, status: "approved", approved_by: "Dr. Arjun Rao" }} />);
    expect(screen.getByText("Approved")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Approve (& sign|request|& queue)|Sign & lock/ })).toBeNull();
    unmount();
    show(<DraftReview draft={{ ...draft, status: "rejected", rejected_reason: "Wrong side" }} />);
    expect(screen.getByText(/Wrong side/)).toBeTruthy();
  });

  it("saves the clinician's examination and plan as their own words", async () => {
    const { DraftReview } = await import("../src/components/DraftReview");
    const { show } = await import("./app");
    const draft = DRAFT("F4");
    const { user } = show(<DraftReview draft={{ ...draft, content: { ...draft.content, not_documented: ["exam", "sleep"] } }} />);
    await user.type(screen.getByLabelText("Examination"), "Chest clear");
    await user.type(screen.getByLabelText("Plan"), "Repeat bloods");
    await user.click(button("Save clinician documentation"));
    const { content } = await lastBody(`PATCH /drafts/${draft.id}`);
    expect(content.exam.general).toMatchObject({ text: "Chest clear", human_authored: true });
    expect(content.plan).toMatchObject({ text: "Repeat bloods", human_authored: true });
    expect(content.not_documented).toEqual(["sleep"]);
  });
});

describe("ICU readings", () => {
  it("records a reading with its unit, device and time, and offers the device again", async () => {
    server.on("POST /icu/readings", { duplicate: false, chart: "ICU" });
    const { user } = await openApp("/notes?tab=icu", "nurse");
    const form = document.querySelector<HTMLElement>('[data-quick="reading"]')!.closest(".panel, section, form") as HTMLElement;
    const field = (name: RegExp) => within(form).getByLabelText(name, { selector: "input, select" });
    await user.type(document.querySelector<HTMLElement>('[data-quick="reading"]')!, "Heart rate");
    await user.type(field(/^Value(?! and)/), "88");
    await user.type(field(/^Unit/), "bpm");
    await user.type(field(/^Device/), "Monitor 4");
    await user.click(button("Now", form));
    await user.click(form.querySelector<HTMLElement>("[data-save]")!);
    expect(await lastBody("POST /icu/readings")).toMatchObject({ category: "vitals", label: "Heart rate", value: "88", unit: "bpm", device: "Monitor 4" });
    expect(await screen.findByText("Reading recorded")).toBeTruthy();
    await user.clear(field(/^Device/));
    await user.click(await screen.findByRole("button", { name: "Use your last entry: Monitor 4" }));
    expect(field(/^Device/)).toHaveProperty("value", "Monitor 4");
  });
});

describe("discharge", () => {
  beforeEach(() => { server.role = "senior"; });
  it("needs a reason to sign over open alerts, and sends it", async () => {
    const draft = DRAFT("F9");
    const { user } = await openApp("/discharge");
    for (const tab of screen.getAllByRole("tab")) {
      await user.click(tab);
      if (screen.queryByRole("button", { name: "Approve and discharge" })) break;
    }
    const sign = button("Approve and discharge");
    expect(sign.disabled).toBe(true);
    await user.type(screen.getByLabelText(/Why discharge with open alerts/), "Reviewed with the consultant");
    await user.click(sign);
    expect(await lastBody(`POST /drafts/${draft.id}/approve`)).toEqual({ override: { reason: "Reviewed with the consultant" } });
    await user.click(button("Reject"));
    await user.type(screen.getByLabelText("Why reject this summary?"), "Medicines are missing");
    server.on(`POST /drafts/${draft.id}/reject`, { detail: "Already signed" }, 409);
    await user.click(button("Reject with reason"));
    expect((await lastBody(`POST /drafts/${draft.id}/reject`)).reason).toBe("Medicines are missing");
    expect((await screen.findAllByText(/Already signed/)).length).toBeGreaterThan(0);
  });

  it("cannot be signed while a required document is missing", async () => {
    const ready = server.saved("/discharge/readiness");
    ready.ready = false;
    ready.items[2].present = false;
    server.on("GET /discharge/readiness", ready);
    const { user } = await openApp("/discharge");
    for (const tab of screen.getAllByRole("tab")) {
      await user.click(tab);
      if (screen.queryByRole("button", { name: "Approve and discharge" })) break;
    }
    expect(button("Approve and discharge").disabled).toBe(true);
    expect(screen.getAllByText(/Required documentation is missing/).length).toBeGreaterThan(0);
  });

  it("tells a nurse who can sign, and opens every section", async () => {
    const { user } = await openApp("/discharge", "nurse");
    const seen = new Set<string>();
    for (const tab of screen.getAllByRole("tab")) { await user.click(tab); seen.add(screen.getByRole("main").textContent!); }
    expect(seen.size).toBeGreaterThan(2);
    expect([...seen].some((text) => /Only a senior doctor can sign/.test(text))).toBe(true);
    expect(screen.queryByRole("button", { name: "Approve and discharge" })).toBeNull();
  });

  it("clears the sheet, shows it again and changes the print options", async () => {
    const { user } = await openApp("/discharge");
    const clear = document.querySelector<HTMLButtonElement>("button[aria-pressed].btn-ghost")!;
    await user.click(clear);
    expect(clear.getAttribute("aria-pressed")).toBe("true");
    await user.click(screen.getByLabelText("View"));
    expect(clear.getAttribute("aria-pressed")).toBe("false");
    for (const name of ["DRAFT COPY", "LOGO", "PRINT LOGO"]) {
      const box = screen.getByLabelText(name) as HTMLInputElement;
      const before = box.checked;
      await user.click(box);
      expect(box.checked).toBe(!before);
    }
  });
});
