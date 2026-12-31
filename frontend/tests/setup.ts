import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import { server } from "./server";

// What jsdom does not have and the pages use.
window.matchMedia = ((query: string) => ({
  matches: false, media: query, onchange: null, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {}, dispatchEvent: () => false,
})) as typeof window.matchMedia;
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
Element.prototype.scrollIntoView = () => {};
window.scrollTo = () => {};
URL.createObjectURL = () => "blob:test";
URL.revokeObjectURL = () => {};
// jsdom does no layout, so every element looks hidden to code that checks offsetParent (the dialogs' Tab key).
Object.defineProperty(HTMLElement.prototype, "offsetParent", { configurable: true, get() { return this.parentNode; } });

beforeEach(() => {
  server.reset();
  vi.stubGlobal("fetch", server.fetch);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});
