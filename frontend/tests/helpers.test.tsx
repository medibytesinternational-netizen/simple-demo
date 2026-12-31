// The small shared pieces: dates, tables, abbreviations, charts, notices, the preview's data, the theme.
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Abbr, Frequency } from "../src/components/Abbr";
import { BarList, HalfGauge, PillBars, ReferenceValue, TrendChart, parseRange } from "../src/components/charts";
import { describeWrite, timeIn } from "../src/components/feedback";
import { SortTh, TableToolbar, useTable } from "../src/components/tableTools";
import { formatHospitalDate, formatHospitalTime, hospitalAge, hospitalDateKey, hospitalDayNumber, parseHospitalDateTime } from "../src/dates";
import { eventDetail, timeline, upgrade } from "../src/demo/contract";
import { mockRequest, previewPatients } from "../src/demo/mockApi";
import { firstGist } from "../src/pages/PatientOverview";
import { readTheme, useTheme } from "../src/theme";
import { show } from "./app";

describe("hospital dates", () => {
  it("reads a time without a zone as India time", () => {
    expect(parseHospitalDateTime("2026-03-01T10:00:00")!.toISOString()).toBe("2026-03-01T04:30:00.000Z");
    expect(parseHospitalDateTime("2026-03-01T10:00:00Z")!.toISOString()).toBe("2026-03-01T10:00:00.000Z");
    expect(parseHospitalDateTime("not a date")).toBeNull();
    expect(parseHospitalDateTime("  ")).toBeNull();
    expect(parseHospitalDateTime(new Date(Number.NaN))).toBeNull();
  });

  it("puts a late evening in UTC on the next hospital day", () => {
    expect(hospitalDateKey("2026-03-01T20:00:00Z")).toBe("2026-03-02");
    expect(hospitalDayNumber("2026-03-02")! - hospitalDayNumber("2026-03-01")!).toBe(1);
    expect(hospitalDayNumber("")).toBeNull();
    expect(formatHospitalDate("2026-03-01T20:00:00Z")).toBe("02 Mar 2026");
    expect(formatHospitalTime("2026-03-01T20:00:00Z")).toBe("01:30");
  });

  it("counts a birthday only once it has come", () => {
    expect(hospitalAge("1990-06-15", "2026-06-14")).toBe(35);
    expect(hospitalAge("1990-06-15", "2026-06-15")).toBe(36);
    expect(hospitalAge("1990", "2026-06-15")).toBeNull();
  });
});

type Row = { name: string; ward: string; age: number | null };
const ROWS: Row[] = [
  { name: "Bed 10", ward: "Ward 10", age: 70 }, { name: "Bed 2", ward: "ward 2", age: null },
  { name: "Bed 1", ward: "Ward 1", age: 8 }, { name: "Bed 3", ward: "Ward 10", age: 41 },
];
function DemoTable({ needsFirst }: { needsFirst?: (row: Row) => number }) {
  const table = useTable(ROWS, {
    search: (r) => r.name, filters: [{ key: "ward", label: "Ward", get: (r) => r.ward }],
    sorts: { name: (r) => r.name, age: (r) => r.age }, needsFirst,
  }, { name: "Name", age: "Age" });
  return (
    <>
      <TableToolbar table={table} label="beds" refresh={{ updatedAt: Date.UTC(2026, 2, 1), onRefresh: () => {} }} />
      <table>
        <thead><tr><SortTh table={table} col="name">Name</SortTh><SortTh table={table} col="age" numeric>Age</SortTh></tr></thead>
        <tbody>{table.shown.map((r) => <tr key={r.name}><td>{r.name}</td></tr>)}</tbody>
      </table>
    </>
  );
}
const order = () => screen.getAllByRole("cell").map((cell) => cell.textContent);

describe("tables", () => {
  it("lists the filter choices in reading order: 1, 2, 10", () => {
    render(<DemoTable />);
    expect(within(screen.getByLabelText("Ward")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Ward: all", "Ward 1", "ward 2", "Ward 10"]);
  });

  it("sorts up, then down, then back to the first order, with empty values last when sorting up", () => {
    render(<DemoTable />);
    const age = screen.getByRole("button", { name: /Age/ });
    fireEvent.click(age);
    expect(order()).toEqual(["Bed 1", "Bed 3", "Bed 10", "Bed 2"]);
    expect(age.closest("th")).toHaveProperty("ariaSort", "ascending");
    fireEvent.click(age);
    expect(order()).toEqual(["Bed 2", "Bed 10", "Bed 3", "Bed 1"]);
    fireEvent.click(age);
    expect(order()).toEqual(["Bed 10", "Bed 2", "Bed 1", "Bed 3"]);
    fireEvent.click(screen.getByRole("button", { name: /Name/ }));
    expect(order()).toEqual(["Bed 1", "Bed 2", "Bed 3", "Bed 10"]);
  });

  it("filters by text and by column, says how many are shown, and clears", () => {
    render(<DemoTable needsFirst={(r) => (r.age === null ? 0 : 1)} />);
    expect(order()[0]).toBe("Bed 2");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "bed 1" } });
    expect(order()).toEqual(["Bed 10", "Bed 1"]);
    fireEvent.change(screen.getByLabelText("Ward"), { target: { value: "Ward 1" } });
    expect(order()).toEqual(["Bed 1"]);
    expect(screen.getByRole("status").textContent).toContain("1 of 4 shown");
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(order()).toHaveLength(4);
  });
});

describe("abbreviations", () => {
  it("explains a known code and leaves other text alone", () => {
    render(<><Abbr code="mrn">MRN</Abbr><Abbr>Plain words</Abbr></>);
    const code = screen.getByText("MRN");
    expect(code.tagName).toBe("ABBR");
    expect(code.getAttribute("title")).toBe("Medical record number");
    expect(code.getAttribute("aria-label")).toBe("MRN, Medical record number");
    expect(code.hasAttribute("tabindex")).toBe(false);
    expect(screen.getByText("Plain words").tagName).not.toBe("ABBR");
  });

  it("marks only whole frequency words and never changes the text", () => {
    const { container } = render(<Frequency text="1 tab BD; food PRN, BODY" />);
    expect(container.textContent).toBe("1 tab BD; food PRN, BODY");
    expect([...container.querySelectorAll("abbr")].map((a) => a.textContent)).toEqual(["BD", "PRN"]);
    expect(render(<Frequency text={null} />).container.textContent).toBe("");
  });
});

describe("charts", () => {
  it("draws bars as links, buttons or plain rows, with the exact value", () => {
    const pick = vi.fn();
    show(<BarList unit="beds" scope="Today" ariaLabel="Wards" items={[
      { key: "a", label: "ICU", value: 4, to: "/patients" }, { key: "b", label: "Ward", value: 8, onSelect: pick, note: "full" }, { key: "c", label: "OPD", value: 0 },
    ]} />);
    expect(screen.getByRole("link", { name: "ICU. 4 beds" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Ward/ }));
    expect(pick).toHaveBeenCalledOnce();
    expect(within(screen.getByRole("list")).getAllByRole("listitem")).toHaveLength(3);
  });

  it("says so when there is nothing to draw", () => {
    render(<><BarList items={[]} /><PillBars items={[]} ariaLabel="x" /><TrendChart points={[]} unit="mg" title="Creatinine" /></>);
    expect(screen.getAllByText("No data to show.")).toHaveLength(2);
    expect(screen.getByText("No readings recorded for creatinine.")).toBeTruthy();
  });

  it("lists every reading of a trend and does not invent one from a single reading", () => {
    const points = [{ at: "2026-03-01T10:00:00", value: 1.2 }, { at: "2026-03-02T10:00:00", value: 1.8 }];
    const { rerender } = render(<TrendChart points={points} unit="mg/dL" title="Creatinine" reference={{ low: 0.7, high: 1.3, text: "0.7-1.3" }} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("1.2 mg/dL at 1 Mar, 10:00; 1.8 mg/dL at 2 Mar, 10:00");
    rerender(<TrendChart points={points.slice(0, 1)} unit="mg/dL" title="Creatinine" />);
    expect(screen.getByText(/not enough history for a trend/)).toBeTruthy();
  });

  it("reads simple reference ranges only", () => {
    expect(parseRange("3.5 \u2013 5.1")).toEqual({ low: 3.5, high: 5.1 });
    expect(parseRange("> 60")).toEqual({ low: 60 });
    expect(parseRange("<5.7")).toEqual({ high: 5.7 });
    expect(parseRange("see note")).toBeNull();
    expect(parseRange("")).toBeNull();
  });

  it("says whether a value is below, within or above its range", () => {
    render(<>
      <ReferenceValue name="eGFR" value={38} unit="mL/min" reference="> 60" flag="low" collectedAt="2026-03-01T10:00:00" />
      <ReferenceValue name="K" value="4.0" unit="mmol/L" reference="3.5-5.1" />
      <ReferenceValue name="HbA1c" value={9} unit="%" reference="< 5.7" flag="high" />
      <ReferenceValue name="Culture" value="No growth" unit="" reference="none" />
    </>);
    expect(screen.getByText("below range")).toBeTruthy();
    expect(screen.getByText("within range")).toBeTruthy();
    expect(screen.getByText("above range")).toBeTruthy();
    expect(screen.queryByRole("img", { name: /Culture/ })).toBeNull();
  });

  it("shows shares and a gauge with their figures", () => {
    render(<>
      <PillBars ariaLabel="Beds" highlight="icu" markerAt={0.8} markerLabel="Limit" items={[{ key: "icu", label: "ICU", valueText: "4 of 5", share: 0.8 }, { key: "w", label: "Ward", valueText: "0 of 9", share: 0 }]} />
      <HalfGauge value={3} max={4} label="Beds" caption="3 of 4 in use" segments={[{ key: "u", label: "In use", value: 3, tone: "fill" }]} />
    </>);
    expect(screen.getByLabelText("ICU. 4 of 5")).toBeTruthy();
    expect(screen.getByText("75%")).toBeTruthy();
  });
});

describe("notices after a write", () => {
  it("names what was done, with the server's time when it sent one", () => {
    const event = { kind: "write" as const, method: "PATCH", path: "/tasks/t1?x=1", body: '{"status":"completed"}', data: { created_at: "2026-03-01T10:00:00" } };
    expect(describeWrite(event)).toEqual({ what: "Task completed", page: "tasks", time: "2026-03-01T10:00:00" });
    expect(describeWrite({ ...event, body: "not json" })!.what).toBe("Task updated");
    expect(describeWrite({ ...event, method: "POST", path: "/icu/readings", body: null, data: { duplicate: true } })!.what).toBe("Already recorded, nothing was added");
    expect(describeWrite({ ...event, path: "/something/else" })).toBeNull();
    expect(timeIn({ recorded_at: "body" }, {})).toBe("body");
    expect(timeIn(null, null)).toBeNull();
  });
});

describe("the preview's data", () => {
  const event = (id: string, type: string, source: string, at: string, extra = {}) => ({ id, type, source, occurred_at: at, author_name: "Dr. A", ...extra });
  const data = { "/patients/pat_ravi/timeline?limit=250": { events: [
    event("e1", "note", "human", "2026-03-01T10:00:00"), event("e2", "lab", "F4", "2026-03-02T10:00:00", { author_type: "model", approved_by: "Dr. B" }),
    event("e3", "lab", "Zeta_feed", "2026-03-03T10:00:00", { author_type: "model", supersedes_event_id: "e1" }), event("e4", "alert", "fhir:x", "2026-03-04T10:00:00"),
  ] } };

  it("lists types and sources in plain character order, like the server", () => {
    const found = timeline(data, "pat_ravi", "")!;
    expect(found.facets.types).toEqual(["alert", "lab", "note"]);
    expect(found.facets.sources).toEqual([
      { source: "F4", label: "Progress note draft" }, { source: "Zeta_feed", label: "Zeta feed" },
      { source: "fhir:x", label: "fhir:x" }, { source: "human", label: "Typed by a person" },
    ]);
    expect(found.events.map((e: any) => e.id)).toEqual(["e4", "e3", "e2", "e1"]);
    expect(timeline(data, "someone_else", "")).toBeUndefined();
  });

  it("filters by type, source and time", () => {
    const ids = (query: string) => timeline(data, "pat_ravi", query)!.events.map((e: any) => e.id);
    expect(ids("types=lab,note&limit=2")).toEqual(["e3", "e2"]);
    expect(ids("source=f4")).toEqual(["e2"]);
    expect(ids("after=2026-03-02T00:00:00&before=2026-03-04T00:00:00")).toEqual(["e3", "e2"]);
  });

  it("says who drafted, approved and replaced each event", () => {
    const [, e3, e2, e1] = timeline(data, "pat_ravi", "")!.events;
    expect(e2.authorship).toBe("Drafted by Dr. A, approved by Dr. B");
    expect(e3.authorship).toBe("Drafted by Dr. A, not yet approved");
    expect(e1).toMatchObject({ authorship: "Recorded by Dr. A", superseded_by: "e3" });
    expect(eventDetail(data, { ...event("e9", "x", "", ""), author_name: "" })).toMatchObject({ source_label: "Unknown source", supersedes: [] });
  });

  it("takes the medicine's name from the home list without its dose", () => {
    const names = (labels: string[]) => upgrade("/medications/reconciliation", { discrepancies: labels.map((home_med) => ({ home_med })) }, {}).discrepancies.map((d: any) => d.drug);
    expect(names(["Metformin 500 mg BD", "Insulin  glargine   10 units", "Aspirin", "Vitamin B12", ""])).toEqual(["Metformin", "Insulin  glargine", "Aspirin", "Vitamin B12", ""]);
  });

  it("works out what still needs a reason at discharge", () => {
    const ready = upgrade("/discharge/readiness", { items: [] }, {
      "/alerts": { alerts: [{ id: "a", title: "K+", status: "open", severity: "critical" }, { id: "b", status: "open", severity: "low" }] },
      "/tasks": { tasks: [{ id: "t", title: "Call", status: "accepted" }, { id: "u", status: "completed" }] },
      "/medications/reconciliation": { discrepancies: [{ id: "d", home_med: "Metformin 500 mg", kind: "not_ordered" }] },
    });
    expect(ready.needs_override).toBe(true);
    expect(ready.warnings).toEqual({
      open_critical_alerts: [{ id: "a", title: "K+" }], open_tasks: [{ id: "t", title: "Call" }],
      unresolved_medicine_differences: [{ id: "d", title: "Metformin - not ordered" }],
    });
    expect(upgrade("/meta", {}, {}).user.role).toBe("doctor");
    expect(upgrade("/meta", null as any, {})).toBeNull();
  });

  it("answers reads from its saved records and refuses every write", async () => {
    const events = (await mockRequest("GET", "/patients/pat_ravi/timeline?limit=5")).events;
    expect(events).toHaveLength(5);
    expect((await mockRequest("GET", `/events/${events[0].id}`)).id).toBe(events[0].id);
    expect((await mockRequest("GET", "/patients/pat_ravi")).patient.id).toBe("pat_ravi");
    expect((await mockRequest("GET", "/hospital/patients")).patients.length).toBeGreaterThan(0);
    expect(await mockRequest("GET", "/drafts?feature=F99&limit=1")).toEqual({ drafts: [] });
    expect((await mockRequest("GET", "/audit")).audit.length).toBeGreaterThan(0);
    expect(Object.keys(previewPatients())).toEqual(["pat_ravi"]);
    await expect(mockRequest("GET", "/nowhere")).rejects.toMatchObject({ status: 404 });
    await expect(mockRequest("POST", "/tasks")).rejects.toMatchObject({ status: 403 });
  });
});

it("shortens a note to its first readable lines, without the stops at the end", () => {
  expect(firstGist({ plan: ["Rest. ; ", { text: "Fluids..." }, "Third"] }, ["plan"])).toBe("Rest; Fluids");
  expect(firstGist({ plan: "", summary: { text: "Stable." } }, ["plan", "summary"])).toContain("Stable");
  expect(firstGist({ plan: [" . ; ", "Home"] }, ["plan"])).toBe("Home");
});

it("keeps the chosen theme and follows the computer until one is chosen", () => {
  function Toggle() { const { theme, toggle } = useTheme(); return <button onClick={toggle}>{theme}</button>; }
  render(<Toggle />);
  expect(document.documentElement.dataset.theme).toBe("light");
  act(() => screen.getByRole("button").click());
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(localStorage.getItem("mb-theme")).toBe("dark");
  expect(readTheme()).toBe("dark");
});
