import { describe, expect, it, vi } from "vitest";
import * as api from "../src/api";
import { openReviewCopy } from "../src/features/f12/openReviewCopy";
import { server } from "./server";

const bytes = (text: string) => new TextEncoder().encode(text).buffer;
/** A passkey device that answers with bytes whose base64 has "+", "/" and "=", which must be changed for the server. */
function passkeyDevice(fail?: unknown) {
  const made = new Uint8Array([251, 255, 254, 250]).buffer;
  const credential = {
    id: "cred", rawId: made, type: "public-key", authenticatorAttachment: null, getClientExtensionResults: () => ({}),
    response: { clientDataJSON: bytes("client"), attestationObject: made, getTransports: () => ["usb"], authenticatorData: made, signature: made, userHandle: null },
  };
  const answer = vi.fn(async (_options: any) => { return fail ? Promise.reject(fail) : credential; });
  vi.stubGlobal("navigator", { credentials: { create: answer, get: answer } });
  vi.stubGlobal("PublicKeyCredential", class {});
  return answer;
}
const named = (name: string) => Object.assign(new Error("raw browser text"), { name });

describe("requests", () => {
  it("names the open patient and marks JSON", async () => {
    api.session.setPatient("pat_1");
    await api.post("/tasks", { a: 1 });
    const [call] = server.sent("POST /tasks");
    expect(call.headers.get("X-Patient-Id")).toBe("pat_1");
    expect(call.headers.get("Content-Type")).toBe("application/json");
  });

  it("passes on the server's reason", async () => {
    server.on("GET /a", { detail: [{ msg: "Too short" }, { other: 1 }] }, 422);
    await expect(api.get("/a")).rejects.toMatchObject({ status: 422, message: 'Too short; {"other":1}' });
    server.on("GET /b", {}, 400);
    await expect(api.get("/b")).rejects.toBeInstanceOf(api.ApiError);
  });

  it("says the server cannot be reached, whether the network or the proxy fails", async () => {
    vi.stubGlobal("fetch", async () => { throw new TypeError("network"); });
    await expect(api.get("/a")).rejects.toMatchObject({ status: 0, message: api.BACKEND_UNREACHABLE });
    vi.stubGlobal("fetch", async () => new Response("<html>", { status: 502 }));
    await expect(api.post("/a")).rejects.toMatchObject({ status: 502, message: api.BACKEND_UNREACHABLE });
  });

  it("forgets the patient and tells the app when the session has ended", async () => {
    api.session.setPatient("pat_1");
    const ended = vi.fn();
    window.addEventListener(api.SIGNED_OUT_EVENT, ended, { once: true });
    server.on("GET /tasks", { detail: "Session ended" }, 401);
    await expect(api.get("/tasks")).rejects.toMatchObject({ status: 401 });
    expect(ended).toHaveBeenCalledOnce();
    expect(api.session.patient()).toBeNull();
  });

  it("asks for the password once when the server wants it again, then repeats the request", async () => {
    let confirmed = false;
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      if (url === "/api/auth/reauth") { confirmed = JSON.parse(String(init.body)).password === "right"; return new Response("{}"); }
      return confirmed ? new Response('{"code":"c"}') : new Response('{"detail":"Confirm"}', { status: 403, headers: { "X-MediBytes-Reauth": "required" } });
    });
    api.setPasswordPrompt(async () => null);
    await expect(api.post("/accounts/x/reset-code")).rejects.toMatchObject({ status: 403 });
    api.setPasswordPrompt(async () => "right");
    expect(await api.post("/accounts/x/reset-code")).toEqual({ code: "c" });
    api.setPasswordPrompt(null);
  });

  it("gives no test logins when the answer is odd or the server fails", async () => {
    server.on("GET /auth/demo", { enabled: true, roles: "x" });
    expect(await api.localDemoRoles()).toBeNull();
    server.on("GET /auth/demo", {}, 500);
    expect(await api.localDemoRoles()).toBeNull();
  });
});

describe("recording ids", () => {
  it("uses the browser's own unique id", () => {
    expect(api.newAudioId()).toMatch(/^[0-9a-f-]{36}$/);
    expect(api.newAudioId()).not.toBe(api.newAudioId());
  });

  it("makes 32 random hex digits where that is missing (a page without https)", () => {
    const real = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: (list: Uint8Array) => real.getRandomValues(list) });
    expect(api.newAudioId()).toMatch(/^[0-9a-f]{32}$/);
    expect(new Set(Array.from({ length: 200 }, api.newAudioId)).size).toBe(200);
  });
});

describe("voice notes", () => {
  it("sends the recording for the open visit and waits for the draft", async () => {
    vi.useFakeTimers();
    server.on("POST /notes/transcribe", { audio_id: "aud_1" });
    const states = [{ job_status: "running" }, { job_status: "succeeded", draft: { id: "d1" } }];
    server.on("GET /notes/transcriptions/aud_1", () => ({ status: 200, body: states.shift() }));
    const made = api.generateVoiceDraft(new Blob(["x"]), "a.webm", "F4", "nurse");
    await vi.runAllTimersAsync();
    expect((await made).id).toBe("d1");
    const [call] = server.sent("POST /notes/transcribe");
    expect(call.path).toMatch(/encounter_id=enc_ipd_1&audio_id=[0-9a-f-]{36}$/);
    expect([call.body.get("feature"), call.body.get("role")]).toEqual(["F4", "nurse"]);
  });

  it("passes on why a recording failed", async () => {
    vi.useFakeTimers();
    server.on("GET /notes/transcriptions/a", { job_status: "failed", job_error: "No speech" });
    const failed = expect(api.waitForTranscription("a", "e")).rejects.toThrow("No speech");
    await vi.runAllTimersAsync();
    await failed;
  });
});

describe("passkeys", () => {
  const options = { challenge: "-_8", user: { id: "dQ", name: "u" }, excludeCredentials: [{ id: "dQ", type: "public-key" }], allowCredentials: [{ id: "dQ" }] };

  it("sends a new passkey as text without +, / or =", async () => {
    const device = passkeyDevice();
    server.on("POST /auth/passkeys/options", { options });
    await api.addPasskey("Blue key", "123456");
    const asked = device.mock.calls[0][0].publicKey;
    expect([...new Uint8Array(asked.challenge)]).toEqual([251, 255]);
    expect(new TextDecoder().decode(asked.excludeCredentials[0].id)).toBe("u");
    const { credential, name } = server.sent("POST /auth/passkeys")[0].body;
    expect(name).toBe("Blue key");
    expect(credential.rawId).toBe("-__--g");
    expect(credential.response).toEqual({ clientDataJSON: "Y2xpZW50", attestationObject: "-__--g", transports: ["usb"] });
    expect(server.sent("POST /auth/passkeys/options")[0].body).toEqual({ code: "123456" });
  });

  it("signs in and removes the last passkey with the passkey itself", async () => {
    passkeyDevice();
    server.on("POST /auth/login/passkey/options", { options });
    server.on("POST /auth/login/passkey", { user: { id: "u", name: "U", role: "nurse", home: "/" } });
    expect((await api.finishSignInWithPasskey()).user.id).toBe("u");
    expect(api.session.signedIn()!.id).toBe("u");
    expect(server.sent("POST /auth/login/passkey")[0].body.credential.response).toMatchObject({ signature: "-__--g", userHandle: null });
    server.on("POST /auth/passkeys/confirm-options", { options });
    await api.removePasskeyWithPasskey("k1");
    expect(server.sent("POST /auth/passkeys/remove")[0].body).toMatchObject({ id: "k1", credential: { id: "cred" } });
  });

  it("explains a cancelled or repeated passkey in plain words", async () => {
    server.on("POST /auth/passkeys/options", { options });
    server.on("POST /auth/login/passkey/options", { options });
    passkeyDevice(named("InvalidStateError"));
    await expect(api.addPasskey("k")).rejects.toThrow("already registered");
    passkeyDevice(named("NotAllowedError"));
    await expect(api.finishSignInWithPasskey()).rejects.toThrow("cancelled or timed out");
    passkeyDevice("odd");
    await expect(api.addPasskey("k")).rejects.toThrow("did not work");
  });
});

describe("opening files", () => {
  const tab = () => { const made = { location: { href: "" }, opener: {}, close: vi.fn() }; vi.stubGlobal("open", vi.fn(() => made)); return made; };

  it("points the new tab at the file and cuts its link back to the app", async () => {
    const made = tab();
    server.on("GET /documents/doc%201/file", "file");
    await api.openStoredFile("doc 1");
    expect(made).toMatchObject({ opener: null, location: { href: "blob:test" } });
    expect(server.sent("GET /documents/doc%201/file")).toHaveLength(1);
  });

  it("closes the tab when the file cannot be read, and explains a blocked one", async () => {
    const made = tab();
    server.on("GET /documents/d/file", { detail: "Gone" }, 404);
    await expect(api.openStoredFile("d")).rejects.toThrow("Gone");
    expect(made.close).toHaveBeenCalledOnce();
    vi.stubGlobal("open", () => null);
    await expect(api.openStoredFile("d")).rejects.toThrow("blocked the new tab");
  });

  it("opens the claim copy, and says why a page cannot open", async () => {
    const made = tab();
    server.on("GET /revenue/claim-prep/pack.html", "<p>copy</p>");
    await openReviewCopy();
    await openReviewCopy();
    expect(made.location.href).toBe("blob:test");
    const alert = vi.fn();
    vi.stubGlobal("alert", alert);
    server.on("GET /print", { detail: "Not signed yet" }, 409);
    api.openApiWindow("/print");
    await vi.waitFor(() => expect(alert).toHaveBeenCalledWith("Not signed yet"));
  });

  it("uploads a report as a file", async () => {
    await api.uploadDocument(new File(["x"], "a.pdf"));
    const [call] = server.sent("POST /documents/upload");
    expect(call.body.get("file").name).toBe("a.pdf");
    expect(call.headers.get("Content-Type")).toBeNull();
  });
});
