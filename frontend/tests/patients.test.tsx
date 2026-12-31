// Registering a patient, recording a consultation, the patient's profile, and reports from outside.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { apiFetch, session } from "../src/api";
import { CONSENT_MESSAGE, VoiceInput } from "../src/components/VoiceInput";
import { PatientDrawer } from "../src/components/PatientDrawer";
import { PatientForm, validatePatient } from "../src/components/PatientForm";
import { address, openApp, show } from "./app";
import { server } from "./server";

const button = (name: string | RegExp, inside: HTMLElement = document.body) => within(inside).getByRole("button", { name }) as HTMLButtonElement;
const lastBody = async (request: string) => { await waitFor(() => expect(server.sent(request).length).toBeGreaterThan(0)); return server.sent(request).at(-1)!.body; };
const audio = (name = "visit.webm", type = "audio/webm") => new File(["sound"], name, { type });
const fileBox = (accept: string) => document.querySelector<HTMLInputElement>(`input[type=file][accept*="${accept}"]`)!;
const big = (file: File) => Object.defineProperty(file, "size", { value: 30 * 1024 * 1024 });

describe("voice recording", () => {
  const NOTE = { present_illness: "Cough", examination_findings: "", previous_diagnosis: "", plan_of_management: "", diet_instructions: "", general_instructions: "" };
  const DONE = { audio_id: "a", job_status: "succeeded", transcript: "Cough for two weeks", transcript_event_id: "evt_t", note_content: NOTE };

  it("records nothing without the patient's consent", async () => {
    const { user } = show(<VoiceInput consentGranted={false} />);
    await user.click(button("Record audio"));
    expect(screen.getByRole("alert").textContent).toBe(CONSENT_MESSAGE);
    await user.click(button("Upload voice"));
    expect(screen.getByRole("alert").textContent).toBe(CONSENT_MESSAGE);
    expect(server.calls).toHaveLength(0);
  });

  it("explains a browser without a microphone, and a refused one", async () => {
    const { user } = show(<VoiceInput consentGranted />);
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: undefined });
    await user.click(button("Record audio"));
    expect(screen.getByRole("alert").textContent).toContain("not available in this browser");
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: async () => { throw new Error("denied"); } } });
    await user.click(button("Record audio"));
    expect((await screen.findByText(/Microphone unavailable: denied/))).toBeTruthy();
  });

  it("records, stops the microphone and sends the sound", async () => {
    const stop = vi.fn();
    class Recorder {
      state = "recording"; mimeType = "audio/webm"; ondataavailable: any; onstop: any;
      start() {}
      stop() { this.state = "inactive"; this.ondataavailable({ data: new Blob(["abc"]) }); this.onstop(); }
    }
    vi.stubGlobal("MediaRecorder", Recorder);
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop }] }) } });
    const capture = vi.fn(async () => {});
    const busy = vi.fn();
    const { user } = show(<VoiceInput consentGranted capture={capture} onBusyChange={busy} />);
    await user.click(button("Record audio"));
    await user.click(await screen.findByRole("button", { name: "Stop & transcribe" }));
    await waitFor(() => expect(capture).toHaveBeenCalledWith(expect.any(Blob), "consultation.webm", "record"));
    expect(stop).toHaveBeenCalled();
    await waitFor(() => expect(busy).toHaveBeenLastCalledWith(false));
  });

  it("refuses a file that is not sound, or is too large", () => {
    show(<VoiceInput consentGranted />);
    fireEvent.change(fileBox("audio"), { target: { files: [new File(["x"], "scan.pdf")] } });
    expect(screen.getByRole("alert").textContent).toContain("Choose wav");
    fireEvent.change(fileBox("audio"), { target: { files: [big(audio())] } });
    expect(screen.getByRole("alert").textContent).toBe("Audio too large (max 25 MB).");
  });

  it("hands over the transcript, or the draft where one is wanted", async () => {
    server.on("POST /notes/transcribe", DONE);
    const onTranscript = vi.fn();
    const { unmount } = show(<VoiceInput consentGranted encounterId="enc_9" onTranscript={onTranscript} />);
    fireEvent.change(fileBox("audio"), { target: { files: [audio()] } });
    await waitFor(() => expect(onTranscript).toHaveBeenCalledWith("Cough for two weeks", "upload", "evt_t", expect.stringMatching(/^[0-9a-f-]{36}$/), NOTE));
    expect(server.calls[0].path).toContain("encounter_id=enc_9");
    unmount();
    server.on("POST /notes/transcribe", { ...DONE, draft: { id: "d1" } });
    const onDraft = vi.fn();
    show(<VoiceInput consentGranted onDraft={onDraft} />);
    fireEvent.change(fileBox("audio"), { target: { files: [audio()] } });
    await waitFor(() => expect(onDraft).toHaveBeenCalledWith({ id: "d1" }, "upload"));
  });

  it("offers to send the same recording again, under the same id, after a server failure", async () => {
    server.on("POST /notes/transcribe", { detail: "Busy" }, 503);
    const { user } = show(<VoiceInput consentGranted encounterId="e" onDraft={() => {}} />);
    fireEvent.change(fileBox("audio"), { target: { files: [audio()] } });
    await user.click(await screen.findByRole("button", { name: "Retry upload" }));
    await waitFor(() => expect(server.sent("POST /notes/transcribe")).toHaveLength(2));
    const [first, second] = server.sent("POST /notes/transcribe").map((c) => c.path);
    expect(second).toBe(first);
  });

  it("passes on why a recording failed, and offers no retry when it cannot help", async () => {
    server.on("POST /notes/transcribe", { audio_id: "a", job_status: "failed", job_error: "No speech found" });
    show(<VoiceInput consentGranted encounterId="e" onDraft={() => {}} />);
    fireEvent.change(fileBox("audio"), { target: { files: [audio()] } });
    expect((await screen.findByRole("alert")).textContent).toBe("No speech found");
    expect(screen.queryByRole("button", { name: "Retry upload" })).toBeNull();
  });
});

describe("new patient", () => {
  const READ = {
    intake_id: "in_1", kind: "audio", filename: "visit.webm", status: "ready", preview: { chief_complaints: ["Cough", "Wheeze"], needs_review: [{ section: "Plan", text: "unclear dose" }] },
    fields: { name: { value: "Mr. Anil Kumar", source: "I am Anil Kumar" }, age: { value: 44, source: "44 years" }, sex: { value: "Male", source: "male" }, allergies: { value: ["Penicillin"], source: "allergic to penicillin" }, problems: { value: ["Asthma"], source: "asthma" } },
  };

  it("fills the form from the recording and the old papers, keeps what was typed, and saves it all", async () => {
    server.on("POST /intake/audio", { ...READ, status: "processing", fields: {} });
    server.on("GET /intake/in_1", READ);
    const wait = globalThis.setTimeout;
    vi.stubGlobal("setTimeout", (run: () => void, ms?: number) => wait(run, ms === 5000 ? 0 : ms)); // the app asks every 5 s
    server.on("POST /intake/document", { intake_id: "in_2", kind: "document", filename: "old.pdf", status: "ready", doc_type: "prescription", fields: { phone: { value: "9876543210", source: "Ph" }, age: { value: 45, source: "45" }, allergies: { value: ["Sulfa"], source: "Sulfa" } }, values: [{ name: "Aspirin", value: "75", unit: "mg", reference_range: "OD" }] });
    server.on("POST /patients", { patient: { id: "pat_new", mrn: "MB-2001", name: "Anil Kumar" }, encounter: { id: "e" }, attached: [{ intake_id: "in_1", kind: "audio", draft_id: "d1" }, { intake_id: "in_2", kind: "document", document_id: "doc_1" }] });
    server.on("GET /documents/doc_1", { ocr_status: "needs_confirmation", filename: "old.pdf" });
    const { user } = await openApp("/patients/new", "admin");
    fireEvent.change(screen.getByLabelText(/^Age/), { target: { value: "46 years" } });
    await user.click(screen.getByLabelText(/consents to recording/));
    fireEvent.change(fileBox("audio"), { target: { files: [audio()] } });
    await waitFor(() => expect(screen.getByLabelText(/^Patient name/)).toHaveProperty("value", "Anil Kumar"));
    fireEvent.change(fileBox(".pdf"), { target: { files: [new File(["x"], "old.pdf")] } });
    await waitFor(() => expect(screen.getByLabelText(/^Phone/)).toHaveProperty("value", "9876543210"));
    expect(screen.getByLabelText(/^Age/)).toHaveProperty("value", "46");
    expect(screen.getByText("Wheeze")).toBeTruthy();
    expect(screen.getByText(/Plan: unclear dose/)).toBeTruthy();
    expect(screen.getByText("Aspirin")).toBeTruthy();
    await user.click(button("Save to record"));
    expect(await lastBody("POST /patients")).toEqual({
      name: "Anil Kumar", age: 46, sex: "Male", phone: "9876543210", allergies: ["Penicillin", "Sulfa"], no_known_allergies: false, problems: ["Asthma"], intake_ids: ["in_1", "in_2"],
    });
    expect(await screen.findByText(/\(MB-2001\) is registered/)).toBeTruthy();
    expect(screen.getByText(/old.pdf still needs a doctor/)).toBeTruthy();
    expect(session.patient()).toBe("pat_new");
    expect(server.sent("POST /drafts/d1/approve")).toHaveLength(0); // an Admin does not sign notes
    await user.click(button("New patient"));
    expect(screen.getByLabelText(/^Patient name/)).toHaveProperty("value", "");
  });

  it("says what is missing and sends nothing", async () => {
    const { user } = await openApp("/patients/new", "admin");
    await user.type(screen.getByLabelText(/^Phone/), "12");
    await user.click(button("Save to record"));
    for (const text of ["Enter the full name.", "Enter the age in years.", "Select the sex.", "Check the phone number.", /Record allergies, or tick/]) expect(screen.getByText(text)).toBeTruthy();
    expect(server.sent("POST /patients")).toHaveLength(0);
  });

  it("shows why a save or a file was refused", async () => {
    server.on("POST /patients", { detail: "This patient is already registered" }, 409);
    server.on("POST /intake/document", { detail: "Unreadable" }, 422);
    const { user } = await openApp("/patients/new", "admin");
    fireEvent.change(fileBox(".pdf"), { target: { files: [big(new File(["x"], "huge.pdf"))] } });
    expect(await screen.findByText("huge.pdf is too large (max 12 MB).")).toBeTruthy();
    fireEvent.change(fileBox(".pdf"), { target: { files: [new File(["x"], "bad.pdf")] } });
    expect(await screen.findByText("bad.pdf: Unreadable")).toBeTruthy();
    await user.type(screen.getByLabelText(/^Patient name/), "Asha Rao");
    await user.type(screen.getByLabelText(/^Age/), "30");
    await user.selectOptions(screen.getByLabelText(/^Sex/), "Female");
    await user.click(document.querySelector("label.npf-wide input[type=checkbox]")!);
    await waitFor(() => expect(button("Save to record").disabled).toBe(false));
    await user.click(button("Save to record"));
    expect((await screen.findAllByText(/already registered/)).length).toBeGreaterThan(0);
    expect((await lastBody("POST /patients"))).toMatchObject({ allergies: [], no_known_allergies: true });
  });
});

describe("the preview's patient form", () => {
  const today = new Date("2026-10-20T06:00:00Z");
  const OK = { name: "Asha Rao", sex: "Female", dob: "1990-01-01", phone: "9876543210", nkda: true };

  it("checks each field", () => {
    expect(validatePatient(OK, today)).toEqual({});
    expect(Object.keys(validatePatient({}, today)).sort()).toEqual(["allergies", "dob", "name", "phone", "sex"]);
    const dob = (value: string) => validatePatient({ ...OK, dob: value }, today).dob;
    expect(dob("2026-10-21")).toContain("future");
    expect(dob("1900-01-01")).toContain("year of birth");
    expect(dob("2026-02-31")).toContain("valid date");
    expect(validatePatient({ ...OK, emergencyPhone: "x" }, today).emergencyPhone).toBeTruthy();
    expect(validatePatient({ ...OK, dob: "" }, today, true).dob).toContain("or the age");
    expect(validatePatient({ ...OK, dob: "", age: "200" }, today, true).dob).toContain("0-130");
    expect(validatePatient({ ...OK, dob: "", age: "44" }, today, true)).toEqual({});
  });

  it("stops a duplicate, then gives back what was entered", async () => {
    const save = vi.fn();
    const { user } = show(<PatientForm title="Register" submitLabel="Save" existing={[{ id: "p1", name: "asha rao" }]} onCancel={() => {}} onSubmit={save} />);
    await user.type(screen.getByLabelText(/^Full name/), "Asha Rao");
    await user.selectOptions(screen.getByLabelText(/^Sex/), "Female");
    fireEvent.change(screen.getByLabelText(/^Date of birth/), { target: { value: "1990-01-01" } });
    await user.type(screen.getByLabelText(/^Phone/), "9876543210");
    fireEvent.change(document.querySelector("#pf-allergies")!, { target: { value: "Sulfa, Latex" } });
    await user.click(button("Save"));
    expect(screen.getByText(/already listed/)).toBeTruthy();
    expect(save).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText(/^Full name/), " Two");
    await user.click(button("Save"));
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ name: "Asha Rao Two", allergies: ["Sulfa", "Latex"], problems: [] }));
  });

  it("marks what was filled in for the person until they change it", async () => {
    const values = { name: "Ravi", age: 58, no_known_allergies: true, problems: ["CKD"] };
    const { user } = show(<PatientForm inline title="" submitLabel="Save" existing={[]} onCancel={() => {}} onSubmit={() => {}}
      prefill={{ version: 1, values, sources: { name: "I am Ravi" } }} />);
    expect(screen.getByText('Filled automatically: "I am Ravi". Check it.')).toBeTruthy();
    expect(screen.getByLabelText("Age in years")).toHaveProperty("value", "58");
    expect(document.querySelector("#pf-allergies")).toHaveProperty("disabled", true);
    await user.type(screen.getByLabelText(/^Full name/), " M");
    expect(screen.queryByText(/I am Ravi/)).toBeNull();
  });
});

describe("the patient list and profile", () => {
  it("filters the list and opens a patient's own record", async () => {
    const { user } = await openApp("/patients");
    const list = screen.getByRole("region", { name: "Patients" });
    const search = screen.getByLabelText("Search patients");
    await user.type(search, "nobody");
    expect(within(list).queryByText("Ravi Menon")).toBeNull();
    await user.click(button("Remove search nobody"));
    expect(within(list).getAllByText("Ravi Menon").length).toBeGreaterThan(0);
    await user.click(button(/Gallery|Cards/));
    await user.click(screen.getAllByRole("button", { name: /^(View|Open) profile for Ravi Menon/ })[0]);
    const profile = await screen.findByRole("dialog");
    const texts: string[] = [];
    for (const name of ["Notes", "Charts", "Documents", "Encounter"]) {
      await user.click(within(profile).getByRole("tab", { name: new RegExp(name) }));
      await waitFor(() => expect(within(profile).queryByText(/Loading/)).toBeNull());
      texts.push(profile.textContent!);
    }
    await waitFor(() => expect(server.calls.some((c) => c.path === "/patients/pat_ravi/state" && c.headers.get("X-Patient-Id") === "pat_ravi")).toBe(true));
    expect(new Set(texts).size).toBe(4);
    expect(texts[2]).toContain("outside_creatinine_12oct.svg");
    await user.click(within(profile).getByRole("tab", { name: /Summary/ }));
    await user.click(button("Open patient dashboard", profile));
    await waitFor(() => expect(address()).toBe("/patient"));
  });

  it("shows results and medicines, and why a profile could not load", async () => {
    server.role = "senior";
    const row: any = { id: "pat_ravi", mrn: "MB-1001", name: "Ravi Menon", age: 58, sex: "Male", status: "active", kind: "IPD", ward: "4B", bed: "12", allergies: [], allergiesKnown: false, problems: [], source: "seed", chartAvailable: true, openAlerts: 0, criticalAlerts: 0, overdueTasks: 0 };
    const { user, unmount } = show(<PatientDrawer row={row} onClose={() => {}} />);
    await user.click(screen.getByRole("tab", { name: "Charts" }));
    expect(await screen.findByText("Lab results")).toBeTruthy();
    expect(screen.getAllByText("Creatinine").length).toBeGreaterThan(0);
    unmount();
    server.on("GET /patients/pat_ravi/state", { detail: "Not your patient" }, 403);
    const again = show(<PatientDrawer row={row} onClose={() => {}} />);
    await again.user.click(screen.getByRole("tab", { name: "Notes" }));
    expect(await screen.findByText("Could not load notes: Not your patient")).toBeTruthy();
    again.unmount();
    const third = show(<PatientDrawer row={{ ...row, chartAvailable: false, status: "discharged" }} onClose={() => {}} />);
    await third.user.click(screen.getByRole("tab", { name: "Charts" }));
    expect(screen.getByText("No clinical record available")).toBeTruthy();
    await third.user.click(screen.getByRole("tab", { name: /Encounter/ }));
    expect(screen.getByText("Most recent encounter discharged")).toBeTruthy();
  });
});

describe("reports from outside", () => {
  const upload = (name = "lab.pdf") => fireEvent.change(fileBox(".pdf"), { target: { files: [new File(["x"], name)] } });

  it("uploads, confirms a doubtful value, adds a missed one and saves to the timeline", async () => {
    const document_ = server.saved("/documents", "senior").documents[0];
    server.on("POST /documents/upload", { id: document_.id, doc_type: "lab_report", ocr_status: "needs_confirmation", events: [], new_alerts: [] });
    server.on(`POST /documents/${document_.id}/commit`, { document: document_, events: [{}, {}] });
    const { user } = await openApp("/documents?tab=inbound");
    upload();
    expect(await screen.findByText(/Upload complete. Check the values/)).toBeTruthy();
    await user.click(screen.getAllByRole("button", { name: "Confirm value" })[0]);
    expect((await lastBody(`POST /documents/${document_.id}/confirm-field`)).index).toBe(document_.extracted.fields.findIndex((f: any) => f.confidence < 0.8));
    await user.click(screen.getByText("Add a value the reader missed"));
    await user.type(screen.getByLabelText("Test name"), "Sodium");
    await user.type(screen.getByLabelText("Result"), "139");
    await user.type(screen.getByLabelText("Unit"), "mmol/L");
    await user.click(button("Add value"));
    expect(await lastBody(`POST /documents/${document_.id}/fields`)).toEqual({ name: "Sodium", value: "139", unit: "mmol/L", reference_range: "", collected_at: "" });
  });

  it.each([
    [{ auto_committed: true, events: [{}], new_alerts: [{ title: "High potassium" }] }, /New alerts: High potassium/],
    [{ auto_commit_error: "locked", events: [], new_alerts: [] }, /did not finish \(locked\)/],
    [{ ocr_status: "needs_manual_entry", events: [], new_alerts: [] }, /No text could be read from this file. Type the values/],
  ])("explains what happened to an upload (%#)", async (result, words) => {
    server.on("POST /documents/upload", { id: "doc_seed_outside", doc_type: "lab_report", ...result });
    await openApp("/documents?tab=inbound");
    upload();
    expect(await screen.findByText(words)).toBeTruthy();
  });

  it("shows why an upload was refused", async () => {
    server.on("POST /documents/upload", { detail: "Not a PDF" }, 415);
    await openApp("/documents?tab=inbound");
    upload();
    expect((await screen.findAllByText(/Not a PDF/)).length).toBeGreaterThan(0);
  });

  it("drafts and exports requests, and matches a record that arrived", async () => {
    const { user } = await openApp("/documents?tab=requisition");
    await user.click(screen.getAllByRole("button", { name: /export/i })[0]);
    await waitFor(() => expect(server.writes().some((c) => /^\/investigation-requests\/.*\/export$/.test(c.path))).toBe(true));
    await user.click(screen.getAllByRole("button", { name: /draft|generate|prepare/i }).find((b) => !/edit/i.test(b.textContent!))!);
    await lastBody("POST /investigation-requests/generate");
    await user.click(screen.getByRole("tab", { name: "Records follow-up" }));
    await user.click((await screen.findAllByRole("button", { name: /export/i }))[0]);
    await waitFor(() => expect(server.writes().some((c) => /^\/document-requests\/.*\/export$/.test(c.path))).toBe(true));
  });
});

it("sends a background refresh as one, so an unattended screen still signs out", async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: Date.now() + 10 * 60_000 });
  server.on("GET /x", {});
  await apiFetch("/x");
  expect(server.calls[0].headers.get("X-MediBytes-Background")).toBe("1");
  fireEvent.keyDown(window, { key: "a" });
  await apiFetch("/x");
  expect(server.calls[1].headers.get("X-MediBytes-Background")).toBeNull();
});
