// No DOM renderer is installed, so the boundary's own methods are exercised directly; the route reset (App keys it
// by path) is checked in the browser.
import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { PageErrorBoundary } from "./PageErrorBoundary";

function findButton(node: ReactNode): ReactElement<{ onClick: () => void; children: ReactNode }> | null {
  if (Array.isArray(node)) return node.map(findButton).find(Boolean) ?? null;
  if (!isValidElement(node)) return null;
  if (node.type === "button") return node as ReactElement<{ onClick: () => void; children: ReactNode }>;
  return findButton((node.props as { children?: ReactNode }).children);
}

function failedBoundary() {
  const boundary = new PageErrorBoundary({ children: createElement("p", null, "page") });
  boundary.state = PageErrorBoundary.getDerivedStateFromError();
  return boundary;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("PageErrorBoundary", () => {
  it("shows the page while nothing has failed", () => {
    const page = createElement("p", null, "page");
    expect(new PageErrorBoundary({ children: page }).render()).toBe(page);
  });

  it("switches to the error screen when a page throws, and logs the error", () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const boundary = failedBoundary();
    boundary.componentDidCatch(new Error("Failed to fetch dynamically imported module"), { componentStack: "" });
    expect(boundary.state).toEqual({ failed: true });
    expect(logged).toHaveBeenCalledTimes(1);
    const screen = boundary.render() as ReactElement<{ role: string }>;
    expect(screen.props.role).toBe("alert");
    expect(findButton(screen)?.props.children).toBe("Reload page");
  });

  it("reloads only when the button is pressed", () => {
    const reload = vi.fn();
    vi.stubGlobal("window", { location: { reload } });
    const button = findButton(failedBoundary().render());
    expect(reload).not.toHaveBeenCalled();
    button!.props.onClick();
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
