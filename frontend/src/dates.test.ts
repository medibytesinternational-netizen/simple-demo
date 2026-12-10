// F-22 / F-23: dates show the hospital clock (IST) whatever time zone the browser is in.
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { formatHospitalDateTime, formatHospitalStamp, hospitalDateKey } from "./dates";

const env = (globalThis as any).process.env as Record<string, string | undefined>; // Node only; no @types/node needed
const original = env.TZ;
beforeAll(() => { env.TZ = "America/New_York"; }); // a browser far from the hospital
afterAll(() => { env.TZ = original; });

describe("hospital time zone", () => {
  it("shows a naive server time as the same IST wall-clock time", () => {
    expect(formatHospitalStamp("2026-12-10T14:05:00")).toBe("10 Dec 2026, 14:05");
  });

  it("converts a UTC instant (new Date().toISOString(), used by the new-patient preview) to IST", () => {
    expect(formatHospitalStamp("2026-12-10T20:00:00.000Z")).toBe("11 Dec 2026, 01:30"); // next day in India
    expect(hospitalDateKey("2026-12-10T20:00:00Z")).toBe("2026-12-11");
  });

  it("respects an explicit offset", () => {
    expect(formatHospitalStamp("2026-12-10T09:00:00+05:30")).toBe("10 Dec 2026, 09:00");
  });

  it("shows an unreadable value as it came instead of 'Invalid Date'", () => {
    expect(formatHospitalStamp("not a date")).toBe("not a date");
    expect(formatHospitalStamp(null)).toBe("");
  });

  it("claim review time (F-23) uses the hospital zone", () => {
    expect(formatHospitalDateTime("2026-12-10T23:30:00Z", "en-IN", { dateStyle: "medium", timeStyle: "short" }))
      .toMatch(/11 Dec 2026.*5:00\s?am/i);
  });
});
