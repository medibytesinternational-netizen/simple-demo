// Every page opens for every role that may see it, with its data, and without an error.
import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ALL_ITEMS } from "../src/components/modules";
import { ROLES, canSee, type AppRole } from "../src/components/roles";
import { openApp } from "./app";
import { server } from "./server";

describe.each(Object.keys(ROLES) as AppRole[])("pages for %s", (role) => {
  it.each(ALL_ITEMS.filter((item) => canSee(role, item.id)).map((item) => [item.label, item.to]))("%s (%s)", async (_label, to) => {
    const errors = vi.spyOn(console, "error");
    await openApp(to, role);
    expect(screen.queryByText("Page not found")).toBeNull();
    expect(screen.queryByText(/not available/i, { selector: "h1, h2" })).toBeNull();
    expect(screen.getByRole("main").textContent!.length).toBeGreaterThan(80);
    expect(server.missing).toEqual([]);
    expect(errors.mock.calls.map((call) => String(call[0]).slice(0, 200))).toEqual([]);
  });
});
