import type { Draft } from "./types";
import { DEMO_MODE, PREVIEW_WRITE_MESSAGE } from "./demo/config";
import { announceApi } from "./components/feedback";
import { clearRecents, rememberPatient } from "./components/recents";
import { BACKGROUND_HEADER, pageUnattended } from "./activity";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const USER_KEY = "mb_user";
const PATIENT_KEY = "mb_patient";

// The open patient is per tab (sessionStorage): every request names it (X-Patient-Id), so a patient opened in
// another tab must never change where this tab's writes go.
function stored(key: string, area: "localStorage" | "sessionStorage" = "localStorage"): string | null {
  try {
    return window[area].getItem(key);
  } catch {
    return null;
  }
}

function store(key: string, value: string | null, area: "localStorage" | "sessionStorage" = "localStorage") {
  try {
    if (value) window[area].setItem(key, value);
    else window[area].removeItem(key);
  } catch {
    // private window: the choice lasts until reload
  }
}

store(PATIENT_KEY, null); // the old shared copy (localStorage), from before the patient was kept per tab

export type SignedInUser = { id: string; name: string; role: string; home: string };

// Who the server's session says is signed in (from /auth/login or /auth/me). Kept in memory only, never
// stored or sent: the server takes the acting user from its own signed cookie.
let signedIn: SignedInUser | null = null;

/**
 * Browser-side memory: who signed in, which patient is open, and, in the offline preview only (no
 * server, no sign-in), which staff member the preview's role menu shows.
 */
export const session = {
  signedIn: () => signedIn,
  user: () => stored(USER_KEY),
  patient: () => stored(PATIENT_KEY, "sessionStorage"),
  setUser: (id: string | null) => store(USER_KEY, id),
  setPatient: (id: string | null) => {
    store(PATIENT_KEY, id, "sessionStorage");
    // UX-01: the offline preview keeps recents in this tab; signed-in staff have theirs on the server (useRecents.ts).
    if (id) { if (DEMO_MODE) rememberPatient(id); } else clearRecents();
  },
};

export const BACKEND_UNREACHABLE =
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

/** Sent with every request: a cookie goes along on its own, this header does not, so writes need it (CSRF). */
const CSRF_HEADER = "X-Requested-With";
const CSRF_VALUE = "MediBytes";
/** Fired when the server says no one is signed in (session expired or ended): the app shows sign-in. */
export const SIGNED_OUT_EVENT = "mb:signed-out";

/** The server answers a high-risk Admin action with 403 and this header when the password was not re-entered in the
 * last five minutes (backend auth.require_recent_password). */
const REAUTH_HEADER = "X-MediBytes-Reauth";
type PasswordPrompt = () => Promise<string | null>;
let askForPassword: PasswordPrompt | null = null;
/** Registered by the signed-in layout (ReauthPrompt): shows the "confirm your password" dialog. */
export function setPasswordPrompt(prompt: PasswordPrompt | null) { askForPassword = prompt; }

/** A request to the API with the session cookie; a failed response throws an ApiError with the server's reason.
 * A high-risk action refused for want of a recent password asks for it once, confirms it with the server (which
 * records it on this session only), and is sent again. */
export async function apiFetch(path: string, options: RequestInit = {}, reauthed = false): Promise<Response> {
  const headers = new Headers(options.headers || {});
  const patient = session.patient();
  headers.set(CSRF_HEADER, CSRF_VALUE);
  if (pageUnattended()) headers.set(BACKGROUND_HEADER, "1"); // does not keep an unattended session alive (activity.ts)
  // A caller may name the patient (a profile opened from a list); otherwise the open patient.
  if (patient && !headers.has("X-Patient-Id")) headers.set("X-Patient-Id", patient);
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { ...options, headers, credentials: "same-origin" });
  } catch {
    throw new ApiError(BACKEND_UNREACHABLE, 0);
  }
  if (response.status === 403 && response.headers.get(REAUTH_HEADER) === "required" && !reauthed && askForPassword) {
    const password = await askForPassword();
    if (password) {
      await apiFetch("/auth/reauth", { method: "POST", body: JSON.stringify({ password }) }, true);
      return apiFetch(path, options, true);
    }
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
    if (response.status === 401 && !path.startsWith("/auth/")) {
      signedIn = null;
      session.setPatient(null); // the next person to sign in on this browser must not inherit the open patient
      window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    }
    throw new ApiError(String(detail), response.status);
  }
  return response;
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  if (DEMO_MODE) return previewRequest<T>(path, options);
  const method = (options.method || "GET").toUpperCase();
  try {
    const response = await apiFetch(path, options);
    const data = response.status === 204 ? undefined : await response.json();
    // Feedback only: tells the Toaster a write went through. Reads are never announced.
    if (method !== "GET") announceApi({ kind: "write", method, path, body: options.body, data });
    return data as T;
  } catch (error) {
    if (method !== "GET" && error instanceof ApiError) announceApi({ kind: "fail", method, path, status: error.status, message: error.message });
    throw error;
  }
}

export const get = <T,>(path: string, options?: RequestInit) => api<T>(path, options);
export const post = <T,>(path: string, body?: any) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const patch = <T,>(path: string, body: any) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });

/** After the right password: signed in, or a code still owed (an authenticator app to use, or to set up now). */
export type SignInResult =
  | { user: SignedInUser }
  | { mfa: "verify"; passkey?: boolean } // passkey: this person can also finish with a passkey
  | { mfa: "setup"; secret: string; uri: string };

/** Signs in with a user name (staff id or email) and password; the server sets the session cookie, unless it asks
 * for an authenticator code first (finishSignIn). */
export async function signIn(username: string, password: string): Promise<SignInResult> {
  const response = await apiFetch("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
  const result = (await response.json()) as SignInResult;
  if ("user" in result) signedIn = result.user;
  return result;
}

/** The second step: a code from the authenticator app or a backup code. backup_codes come back once, after set-up. */
export async function finishSignIn(code: string): Promise<{ user: SignedInUser; backup_codes?: string[] }> {
  const response = await apiFetch("/auth/login/mfa", { method: "POST", body: JSON.stringify({ code }) });
  const result = (await response.json()) as { user: SignedInUser; backup_codes?: string[] };
  signedIn = result.user;
  return result;
}

// ---------- passkeys (WebAuthn), Phase 3 D: the browser's own navigator.credentials, no library ----------
// The server sends options and expects responses in the WebAuthn JSON form (binary values as base64url text).

const toBytes = (text: string): ArrayBuffer => {
  const plain = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
  const bytes = new Uint8Array(plain.length);
  for (let i = 0; i < plain.length; i += 1) bytes[i] = plain.charCodeAt(i);
  return bytes.buffer;
};
const toText = (buffer: ArrayBuffer | null): string | null => {
  if (!buffer) return null;
  let plain = "";
  new Uint8Array(buffer).forEach((b) => { plain += String.fromCharCode(b); });
  return btoa(plain).replace(/\+/g, "-").replace(/\//g, "_").replace(/=/g, "");
};
const withIds = (list: any[] | undefined) => (list ?? []).map((c) => ({ ...c, id: toBytes(c.id) }));

export const passkeysSupported = () => typeof window !== "undefined" && "PublicKeyCredential" in window && !!navigator.credentials;

function passkeyError(err: any): Error {
  // NotAllowedError: cancelled, timed out, or the browser wanted a fresh click. Never shows key material.
  if (err?.name === "NotAllowedError") return new Error("The passkey request was cancelled or timed out. Try again.");
  if (err?.name === "InvalidStateError") return new Error("This passkey is already registered.");
  return err instanceof Error ? err : new Error("The passkey did not work");
}

async function createPasskey(options: any): Promise<any> {
  const publicKey = { ...options, challenge: toBytes(options.challenge), user: { ...options.user, id: toBytes(options.user.id) },
    excludeCredentials: withIds(options.excludeCredentials) };
  let credential: PublicKeyCredential;
  try { credential = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential; } catch (err) { throw passkeyError(err); }
  const response = credential.response as AuthenticatorAttestationResponse;
  return {
    id: credential.id, rawId: toText(credential.rawId), type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment ?? undefined,
    response: { clientDataJSON: toText(response.clientDataJSON), attestationObject: toText(response.attestationObject),
      transports: typeof response.getTransports === "function" ? response.getTransports() : [] },
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

async function getPasskey(options: any): Promise<any> {
  const publicKey = { ...options, challenge: toBytes(options.challenge), allowCredentials: withIds(options.allowCredentials) };
  let credential: PublicKeyCredential;
  try { credential = (await navigator.credentials.get({ publicKey })) as PublicKeyCredential; } catch (err) { throw passkeyError(err); }
  const response = credential.response as AuthenticatorAssertionResponse;
  return {
    id: credential.id, rawId: toText(credential.rawId), type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment ?? undefined,
    response: { clientDataJSON: toText(response.clientDataJSON), authenticatorData: toText(response.authenticatorData),
      signature: toText(response.signature), userHandle: toText(response.userHandle) },
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

/** The second sign-in step with a passkey, after the right password. Never a sign-in on its own. */
export async function finishSignInWithPasskey(): Promise<{ user: SignedInUser }> {
  const started = await apiFetch("/auth/login/passkey/options", { method: "POST" });
  const { options } = (await started.json()) as { options: any };
  const credential = await getPasskey(options);
  const response = await apiFetch("/auth/login/passkey", { method: "POST", body: JSON.stringify({ credential }) });
  const result = (await response.json()) as { user: SignedInUser };
  signedIn = result.user;
  return result;
}

export type MyPasskey = { id: string; name: string; created_at: string; last_used_at: string | null;
  kind: "security_key_or_phone" | "this_computer"; needs_review: boolean };
export const myPasskeys = () => get<{ passkeys: MyPasskey[]; available: boolean; this_computer_allowed: boolean }>("/auth/passkeys");
/** Add a passkey: the server asks for the password again if needed (apiFetch's prompt) and, for someone who already
 * has an authenticator or a passkey, a current code or a backup code. The first passkey returns backup codes. */
export async function addPasskey(name: string, currentCode?: string): Promise<{ ok: boolean; backup_codes?: string[] }> {
  const { options } = await post<{ options: any }>("/auth/passkeys/options", { code: currentCode || null });
  const credential = await createPasskey(options);
  return post<{ ok: boolean; backup_codes?: string[] }>("/auth/passkeys", { credential, name });
}
// code: needed only for one's last second factor (a current authenticator code or a backup code).
export const removePasskey = (id: string, code?: string) => post<{ ok: boolean }>("/auth/passkeys/remove", { id, code });
/** Removes one's last second factor by confirming with that passkey itself. */
export async function removePasskeyWithPasskey(id: string): Promise<void> {
  const started = await apiFetch("/auth/passkeys/confirm-options", { method: "POST" });
  const { options } = (await started.json()) as { options: any };
  const credential = await getPasskey(options);
  await apiFetch("/auth/passkeys/remove", { method: "POST", body: JSON.stringify({ id, credential }) });
}

/** Sets a new password with the one-time code an Admin handed over. Does not sign in. */
export async function resetPasswordWithCode(username: string, code: string, newPassword: string): Promise<void> {
  await apiFetch("/auth/reset", { method: "POST", body: JSON.stringify({ username, code, new_password: newPassword }) });
}

export type MfaStatus = { mode: "off" | "log" | "enforce"; enrolled: boolean; required: boolean; backup_codes_left: number;
  has_second_factor: boolean; passkeys_available: boolean; passkey_on_this_computer_allowed: boolean };
export const changePassword = (current_password: string, new_password: string) =>
  post<{ ok: boolean }>("/auth/password", { current_password, new_password });
export const mfaStatus = () => get<MfaStatus>("/auth/mfa");
// currentCode: a code from the authenticator already set up (or a backup code); the server needs it to replace one.
export const startMfaSetup = (currentCode?: string) => post<{ secret: string; uri: string }>("/auth/mfa/setup", { code: currentCode || null });
export const confirmMfaSetup = (code: string) => post<{ backup_codes: string[] }>("/auth/mfa/confirm", { code });
export const newBackupCodes = (currentCode: string) => post<{ backup_codes: string[] }>("/auth/mfa/backup-codes", { code: currentCode });

/** One of one's own open sessions. No id, address or browser detail is ever sent: only times, how it was signed into
 * and whether it is this browser. The handle only names it for "sign out". */
export type MySession = {
  handle: string; signed_in_at: string; last_active_at: string; ends_by: string;
  method: "password" | "password_totp" | "password_backup_code" | "password_passkey" | "local_demo" | null; current: boolean;
};
export const mySessions = () => get<{ sessions: MySession[] }>("/auth/sessions");
// Both ask for the password again when it was not entered in the last five minutes (apiFetch's prompt).
export const endMySession = (handle: string) => post<{ ended: number }>("/auth/sessions/end", { handle });
export const endMyOtherSessions = () => post<{ ended: number }>("/auth/sessions/end-others");

export type DemoRole = { key: string; label: string; user_id: string };

/**
 * The one-click demo roles, only when the SERVER says local demo sign-in is on (development on this computer, see
 * backend/app/local_demo.py). Otherwise null, and a failed or odd answer is null too: the normal sign-in shows.
 */
export async function localDemoRoles(): Promise<DemoRole[] | null> {
  if (DEMO_MODE) return null;
  try {
    const data = (await (await apiFetch("/auth/demo")).json()) as { enabled?: boolean; roles?: DemoRole[] };
    return data.enabled === true && Array.isArray(data.roles) ? data.roles : null;
  } catch {
    return null;
  }
}

/** Starts (or switches) the server session for one of the four demo roles. The server refuses it anywhere but local development. */
export async function demoSignIn(role: string): Promise<SignedInUser> {
  const response = await apiFetch("/auth/demo", { method: "POST", body: JSON.stringify({ role }) });
  const { user } = (await response.json()) as { user: SignedInUser };
  signedIn = user;
  session.setPatient(null); // a different role must not inherit the patient the last one had open
  return user;
}

/** Who the server's session says is signed in; throws ApiError 401 when no one is. */
export async function signedInUser(): Promise<SignedInUser> {
  const response = await apiFetch("/auth/me");
  const { user } = (await response.json()) as { user: SignedInUser };
  signedIn = user;
  return user;
}

export async function signOut() {
  try {
    await apiFetch("/auth/logout", { method: "POST" });
  } finally {
    signedIn = null;
    session.setPatient(null); // the open patient belongs to the person who signed out
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  }
}

/** Opens a server-rendered page (print view, review pack). The preview serves static copies only. */
export function openApiWindow(path: string) {
  if (!DEMO_MODE) {
    // Fetched, not linked, so the open patient (X-Patient-Id) goes along with the request.
    void openInNewTab(() => apiObjectUrl(path)).catch((error) => window.alert(error?.message || "Could not open the page."));
    return;
  }
  if (path === "/revenue/claim-prep/pack.html") {
    window.open("/demo/claim-pack.html", "_blank", "noopener");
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

/**
 * Any API response (a stored file, a print page) as a local object URL, fetched with the session
 * headers. Accepts a path with or without the "/api" prefix (the server's image_url has it).
 */
export async function apiObjectUrl(path: string): Promise<string> {
  const response = await apiFetch(path.startsWith("/api/") ? path.slice(4) : path);
  return URL.createObjectURL(await response.blob());
}

/** Opens a new tab inside the click, so pop-up blockers allow it, and points it at the URL once it arrives. */
export async function openInNewTab(loadUrl: () => Promise<string>) {
  const tab = window.open("", "_blank");
  // A later window.open, after the await, is no longer inside the click and would be blocked too.
  if (!tab) throw new ApiError("Your browser blocked the new tab. Allow pop-ups for this site and try again.", 0);
  tab.opener = null; // the new page must not be able to reach back to this one (noopener would also drop our own handle)
  try {
    tab.location.href = await loadUrl();
  } catch (error) {
    tab.close();
    throw error;
  }
}

/** Opens a stored document in a new tab, where it can be read and printed. */
export const openStoredFile = (documentId: string) => openInNewTab(() => storedFileUrl(documentId));

export async function uploadDocument(file: File) {
  const form = new FormData();
  form.append("file", file);
  return api<any>("/documents/upload", { method: "POST", body: form });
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

/** An unguessable id for a recording. randomUUID needs a secure page; getRandomValues works everywhere. */
export function newAudioId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}

/** Submit and wait for the feature-specific reviewable draft. */
export async function generateVoiceDraft(
  blob: Blob,
  filename: string,
  feature: string,
  role = "",
): Promise<Draft> {
  const encounterId = await activeEncounterId();
  const audioId = newAudioId();
  const submitted = await transcribeAudio(blob, filename, encounterId, audioId, feature, role);
  const completed = await waitForTranscription(submitted.audio_id, encounterId);
  if (!completed.draft) throw new Error("MediBytes completed the recording without a reviewable draft.");
  return completed.draft;
}
