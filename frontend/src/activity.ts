// The server ends a session after a period with no activity (SESSION_IDLE_SECONDS). Pages refresh themselves in the
// background, and those refreshes must not keep an unattended screen signed in: a request sent while nobody has
// touched the page for a minute is marked as background (api.ts). The server still checks every request; the mark
// can only stop a request from counting as activity, never make one count.

const IDLE_AFTER_MS = 60_000;
let lastInput = Date.now();

const markInput = () => { lastInput = Date.now(); };
if (typeof window !== "undefined") {
  for (const type of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "scroll"]) {
    window.addEventListener(type, markInput, { passive: true, capture: true });
  }
}

// A consultation being recorded is someone using the page though nobody touches it: without this a long recording
// would end the session and be lost at upload (VoiceInput.tsx). The 8-hour absolute limit still applies.
let recordingNow = false;
export const setRecordingInProgress = (on: boolean) => { recordingNow = on; };

/** True when nobody has used the page for a minute: requests sent now are background refreshes. */
export const pageUnattended = () => !recordingNow && Date.now() - lastInput > IDLE_AFTER_MS;

export const BACKGROUND_HEADER = "X-MediBytes-Background";
