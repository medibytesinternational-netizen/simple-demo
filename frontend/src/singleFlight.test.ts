// F-18: a second click while the first request is running is dropped; the next click after it settles works.
import { expect, it } from "vitest";
import { singleFlight } from "./singleFlight";

it("runs one action at a time and drops clicks until it settles, even when it fails", async () => {
  const once = singleFlight();
  let calls = 0;
  let finish!: () => void;
  const action = () => { calls++; return new Promise<void>((resolve) => { finish = resolve; }); };
  once(action);
  once(action); // the double-click
  expect(calls).toBe(1);
  finish();
  await new Promise((r) => setTimeout(r, 0));
  once(() => { calls++; return Promise.reject(new Error("409")); });
  await new Promise((r) => setTimeout(r, 0));
  once(action); // a failure also frees the button
  expect(calls).toBe(3);
});
