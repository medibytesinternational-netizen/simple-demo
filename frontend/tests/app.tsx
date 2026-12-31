import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { vi } from "vitest";
import App from "../src/App";
import { EvidenceProvider } from "../src/components/Evidence";
import { server, type Role } from "./server";

let place = "";
function Place() {
  const location = useLocation();
  place = location.pathname + location.search;
  return null;
}
/** The address the app is showing now. */
export const address = () => place;

export function show(ui: ReactElement, route = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 5_000 } } });
  const user = userEvent.setup();
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}><EvidenceProvider>{ui}<Place /></EvidenceProvider></MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, user, client };
}

/** Opens the whole app at an address, signed in as one of the four roles, and waits for the page's data. */
export async function openApp(route: string, role: Role = "senior") {
  server.role = role;
  // The demo hospital's own day, so "today" and "overdue" mean the same in every run.
  vi.useFakeTimers({ toFake: ["Date"], now: new Date(server.saved("/meta").demo_now) });
  const me = server.saved("/auth/me").user;
  localStorage.setItem(`mb.tour.${me.id}`, "1");
  const opened = show(<App />, route);
  await screen.findByRole("main");
  // Loaded means quiet twice in a row: one answer often starts the next question.
  let quiet = 0;
  await waitFor(() => {
    quiet = opened.client.isFetching() || !opened.client.getQueryCache().getAll().length ? 0 : quiet + 1;
    if (quiet < 2) throw new Error("Still loading");
  }, { timeout: 8_000, interval: 15 });
  return opened;
}
