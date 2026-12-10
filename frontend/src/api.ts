import type { Draft } from "./types";
import { DEMO_MODE, PREVIEW_WRITE_MESSAGE } from "./demo/config";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const PATIENT_KEY = "mb_patient";
// Before SEC-01 the chosen user was kept here and sent as X-User-Id; drop what an old build left behind.
try { window.localStorage.removeItem("mb_user"); } catch { /* storage blocked */ }

/*
 * G2 / F-04: the open patient belongs to this tab. It is kept in sessionStorage, which no other tab can
 * change, so opening patient B in a second tab can never make this tab write to B. localStorage only
 * remembers the patient opened last, to start a brand-new tab on it; after that the tab keeps its own.
 */
let tabPatient: string | null | undefined; // fallback when storage is blocked: lasts until reload

function readPatient(): string | null {
  try {
    const own = window.sessionStorage.getItem(PATIENT_KEY);
    if (own !== null) return own || null; // "" = this tab has deliberately no patient open
    let last: string | null = null;
    try { last = window.localStorage.getItem(PATIENT_KEY); } catch { /* no shared memory */ }
    window.sessionStorage.setItem(PATIENT_KEY, last ?? ""); // fixed for this tab from now on
    return last;
  } catch {
    return tabPatient ?? null;
  }
}

function writePatient(value: string | null) {
  tabPatient = value;
  try { window.sessionStorage.setItem(PATIENT_KEY, value ?? ""); } catch { /* kept in memory */ }
  try {
    if (value) window.localStorage.setItem(PATIENT_KEY, value);
    else window.localStorage.removeItem(PATIENT_KEY);
  } catch { /* new tabs start without a patient */ }
}

/** The signed-in user, as the server reported it (GET /auth/me). The session itself is an HttpOnly
 * cookie the page cannot read; this copy only decides what the UI shows. */
export type SignedInUser = { id: string; name: string; role: string; home: string };
let signedIn: SignedInUser | null = null;

/** Fired when the server answers 401: the session ended, so the shell shows the sign-in page. */
export const SIGNED_OUT_EVENT = "mb:signed-out";

export const session = {
  user: () => signedIn,
  setUser: (user: SignedInUser | null) => { signedIn = user; },
  patient: () => readPatient(),
  setPatient: (id: string | null) => writePatient(id),
};

const BACKEND_UNREACHABLE =
  "Cannot reach the backend API. Start the FastAPI server (uvicorn app.main:app --port 8000) and refresh.";

// UI-preview builds answer from bundled synthetic fixtures and never reach the network.
async function previewRequest<T>(path: string, options: RequestInit): Promise<T> {
  const { mockRequest } = await import("./demo/mockApi");
  try {
    return (await mockRequest(options.method || "GET", path)) as T;
  } catch (error: any) {
    throw new ApiError(error?.message || "UI preview error", error?.status || 500);
  }
}

/** A request to the API with the session headers; a failed response throws an ApiError with the server's reason. */
export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers || {});
  const patient = session.patient();
  // SEC-08: the server refuses state-changing requests without this header (a cross-site page cannot add it).
  // Who is acting comes from the session cookie the browser attaches (SEC-01), never from a header.
  headers.set("X-MediBytes-Client", "web");
  if (patient) headers.set("X-Patient-Id", patient);
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { ...options, headers });
  } catch {
    throw new ApiError(BACKEND_UNREACHABLE, 0);
  }
  if (!response.ok) {
    let detail = response.statusText;
    let fromBackend = false;
    try {
      const data = await response.json();
      fromBackend = true;
      detail = data.detail || detail;
      if (Array.isArray(detail)) {
        detail = detail.map((item: any) => item.msg || JSON.stringify(item)).join("; ");
      }
    } catch {
      // keep status text
    }
    // A non-JSON 5xx comes from the dev proxy when the FastAPI server is not running.
    if (!fromBackend && response.status >= 500) detail = BACKEND_UNREACHABLE;
    if (response.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    throw new ApiError(String(detail), response.status);
  }
  return response;
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  if (DEMO_MODE) return previewRequest<T>(path, options);
  const response = await apiFetch(path, options);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const get = <T,>(path: string) => api<T>(path);
export const post = <T,>(path: string, body?: any) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const patch = <T,>(path: string, body: any) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });

/** Opens a server-rendered page (print view, review pack). The preview serves static copies only. */
export function openApiWindow(path: string) {
  if (!DEMO_MODE) {
    window.open(`/api${path}`, "_blank");
    return;
  }
  if (path === "/revenue/claim-prep/pack.html") {
    window.open("/demo/claim-pack.html", "_blank");
    return;
  }
  window.alert(PREVIEW_WRITE_MESSAGE);
}

/**
 * A stored file (signed OPD note or uploaded report) as a local object URL. Fetched with the
 * session headers, because a plain link would not say which patient is open.
 */
export async function storedFileUrl(documentId: string): Promise<string> {
  if (DEMO_MODE) throw new ApiError(PREVIEW_WRITE_MESSAGE, 403);
  const response = await apiFetch(`/documents/${encodeURIComponent(documentId)}/file`);
  return URL.createObjectURL(await response.blob());
}

/** Opens a new tab inside the click, so pop-up blockers allow it, and points it at the URL once it arrives. */
export async function openInNewTab(loadUrl: () => Promise<string>) {
  const tab = window.open("", "_blank");
  // A later window.open, after the await, is no longer inside the click and would be blocked too.
  if (!tab) throw new ApiError("Your browser blocked the new tab. Allow pop-ups for this site and try again.", 0);
  try {
    tab.location.href = await loadUrl();
  } catch (error) {
    tab.close();
    throw error;
  }
}

/** Opens a stored document in a new tab, where it can be read and printed. */
export const openStoredFile = (documentId: string) => openInNewTab(() => storedFileUrl(documentId));

/** Saves a stored document under its file name (fetched with the session headers, like storedFileUrl). */
export async function downloadStoredFile(documentId: string, filename: string) {
  const url = await storedFileUrl(documentId);
  Object.assign(document.createElement("a"), { href: url, download: filename }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000); // after the browser has taken the file
}

/** What intake read from a recording or an old document, for the new patient form. */
export type IntakeField = { value: any; confidence: number; source: string };
export type Intake = {
  intake_id: string;
  kind: "audio" | "document";
  filename: string;
  status: "pending" | "running" | "ready" | "failed";
  fields: Record<string, IntakeField>;
  method?: string | null;
  error?: string | null;
  doc_type?: string | null;
  /** Recording: the OPD report in the hospital format, shown before saving. */
  preview?: Record<string, any> | null;
  note_content?: MediBytesNote | null;
  needs_review?: NeedsReview[];
  /** Document: values read from it (medicines, results). */
  values?: { name: string; value: string; unit: string; reference_range: string }[];
};

export type MediBytesNote = {
  present_illness: string;
  examination_findings: string;
  previous_diagnosis: string;
  plan_of_management: string;
  diet_instructions: string;
  general_instructions: string;
};
export type NeedsReview = { section: string; text: string };
export type TranscriptionJob = {
  audio_id: string;
  intake_id?: string | null;
  encounter_id: string;
  feature: string;
  role?: string | null;
  filename: string;
  job_status: "queued" | "running" | "succeeded" | "failed";
  job_error?: string | null;
  transcript?: string | null;
  note_content?: MediBytesNote | null;
  needs_review?: NeedsReview[];
  response?: string | null;
  transcript_event_id?: string | null;
  draft_id?: string | null;
  draft?: Draft | null;
  can_retry_upload?: boolean;
  status_check_error?: string | null;
};

export async function intakeDocument(file: File, docType: string) {
  const form = new FormData();
  form.append("file", file);
  form.append("doc_type", docType);
  return api<Intake>("/intake/document", { method: "POST", body: form });
}

const TRANSCRIPTION_POLL_MS = 5_000;
const TRANSCRIPTION_MAX_POLLS = 60;

/** Sends the consented intake recording through the same backend MediBytes client. */
export async function intakeAudio(blob: Blob, filename = "consultation.webm") {
  const form = new FormData();
  form.append("file", blob, filename);
  form.append("consent", "true");
  const receipt = await api<Intake>("/intake/audio", { method: "POST", body: form });
  for (let attempt = 0; attempt < TRANSCRIPTION_MAX_POLLS; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, TRANSCRIPTION_POLL_MS));
    const status = await api<Intake>(`/intake/${encodeURIComponent(receipt.intake_id)}`);
    if (status.status === "ready") return status;
    if (status.status === "failed") throw new Error(status.error || "The recording could not be processed");
  }
  throw new Error("MediBytes is still processing the intake recording. Check the intake again shortly.");
}

/** Submit any encounter recording to the single /notes/transcribe route. */
export async function transcribeAudio(
  blob: Blob,
  filename: string,
  encounterId: string,
  audioId: string,
  feature = "F1",
  role = "",
) {
  const form = new FormData();
  form.append("file", blob, filename);
  form.append("feature", feature);
  if (role) form.append("role", role);
  return api<TranscriptionJob>(
    `/notes/transcribe?encounter_id=${encodeURIComponent(encounterId)}&audio_id=${encodeURIComponent(audioId)}`,
    { method: "POST", body: form },
  );
}

export async function activeEncounterId() {
  const meta = await get<{ encounter: { id: string } }>("/meta");
  return meta.encounter.id;
}

export function getTranscription(audioId: string, encounterId: string) {
  return get<TranscriptionJob>(
    `/notes/transcriptions/${encodeURIComponent(audioId)}?encounter_id=${encodeURIComponent(encounterId)}`,
  );
}

export async function waitForTranscription(audioId: string, encounterId: string) {
  for (let attempt = 0; attempt < TRANSCRIPTION_MAX_POLLS; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, TRANSCRIPTION_POLL_MS));
    const status = await getTranscription(audioId, encounterId);
    if (status.job_status === "failed") throw new Error(status.job_error || "The recording could not be processed");
    if (status.job_status === "succeeded" && status.draft) return status;
  }
  throw new Error("MediBytes is still processing this recording. It remains attached to the consultation; check again shortly.");
}

/** Submit and wait for the feature-specific reviewable draft. */
export async function generateVoiceDraft(
  blob: Blob,
  filename: string,
  feature: string,
  role = "",
): Promise<Draft> {
  const encounterId = await activeEncounterId();
  const audioId = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const submitted = await transcribeAudio(blob, filename, encounterId, audioId, feature, role);
  const completed = await waitForTranscription(submitted.audio_id, encounterId);
  if (!completed.draft) throw new Error("MediBytes completed the recording without a reviewable draft.");
  return completed.draft;
}
