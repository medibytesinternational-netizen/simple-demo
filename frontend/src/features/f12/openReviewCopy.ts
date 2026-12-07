import { apiFetch, openApiWindow, openInNewTab } from "../../api";
import { DEMO_MODE } from "../../demo/config";

const PACK_PATH = "/revenue/claim-prep/pack.html";

// The latest copy's URL stays valid so its tab can be reloaded or printed later; it is freed when a newer copy opens.
let latestUrl: string | null = null;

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
  await openInNewTab(async () => {
    const response = await apiFetch(PACK_PATH);
    const url = URL.createObjectURL(new Blob([await response.text()], { type: "text/html" }));
    if (latestUrl) URL.revokeObjectURL(latestUrl);
    latestUrl = url;
    return url;
  });
}
