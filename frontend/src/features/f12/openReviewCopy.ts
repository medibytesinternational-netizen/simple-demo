import { ApiError, openApiWindow, session } from "../../api";
import { DEMO_MODE } from "../../demo/config";

const PACK_PATH = "/revenue/claim-prep/pack.html";

/**
 * Opens the claim review copy for the patient open in this session.
 *
 * A plain link (window.open on the API URL) cannot send the session headers, so the server
 * falls back to its default patient and the copy shows the wrong person. This fetches the
 * page with the same headers as every other request and opens it from a local object URL.
 */
export async function openReviewCopy(): Promise<void> {
  if (DEMO_MODE) {
    openApiWindow(PACK_PATH);
    return;
  }
  // Open the tab inside the click so pop-up blockers allow it; fill it once the page arrives.
  const tab = window.open("", "_blank");
  try {
    const headers = new Headers();
    const user = session.user();
    const patient = session.patient();
    if (user) headers.set("X-User-Id", user);
    if (patient) headers.set("X-Patient-Id", patient);
    let response: Response;
    try {
      response = await fetch(`/api${PACK_PATH}`, { headers });
    } catch {
      throw new ApiError("The review copy could not be opened because the server did not respond.", 0);
    }
    if (!response.ok) throw new ApiError(`The review copy could not be opened (error ${response.status}).`, response.status);
    const blob = new Blob([await response.text()], { type: "text/html" });
    const url = URL.createObjectURL(blob);
    if (tab) tab.location.href = url;
    else window.open(url, "_blank");
    // Keep the URL alive long enough for the new tab to load it.
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (error) {
    tab?.close();
    throw error;
  }
}
