import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { post } from "../../api";
import { hospitalDateTimeInput } from "../../dates";
import { useCan } from "../../session";
import { READING_CATEGORIES, needsUnit, readingOk } from "./types";
import type { ReadingBody, ReadingCategory, ReadingResult } from "./types";
import { Panel } from "../../components/ui";
import { DEMO_MODE } from "../../demo/config";

const LAST_DEVICE = "mb.icu.lastDevice"; // cleared at sign-out with the recent patients (components/recents.ts)

// Keypad hint only: categories whose values are numbers. Others (and vitals, which can be "120/80") keep the full keyboard.
const NUMBER_ENTRY = new Set<string>(["ventilator", "infusion", "intake_output"]);

function nowLocal(): string {
  return hospitalDateTimeInput();
}

/** Record one ICU or ward reading with its unit, device and time. Mounted by the lead on the ICU tab. */
export default function IcuReadingForm({
  encounterId,
  onRecorded,
}: {
  encounterId?: string;
  onRecorded?: (result: ReadingResult) => void;
}) {
  const allowed = useCan("record_reading");
  const queryClient = useQueryClient();
  const [category, setCategory] = useState<ReadingCategory>("vitals");
  const [label, setLabel] = useState("");
  const [value, setValue] = useState("");
  const [unit, setUnit] = useState("");
  const [device, setDevice] = useState("");
  const [recordedAt, setRecordedAt] = useState(nowLocal());
  const [notice, setNotice] = useState("");
  // UX-24: the device of the last reading recorded in this browser session; offered as a chip, never filled in.
  const [lastDevice, setLastDevice] = useState(() => { try { return window.sessionStorage.getItem(LAST_DEVICE) || ""; } catch { return ""; } });

  const record = useMutation({
    mutationFn: (body: ReadingBody) => post<ReadingResult>("/icu/readings", body),
    onSuccess: (result) => {
      setNotice(
        result.duplicate ? "Already recorded: nothing was added." : `Recorded on the ${result.chart ?? ""} chart.`,
      );
      if (!result.duplicate) {
        if (device.trim()) {
          try { window.sessionStorage.setItem(LAST_DEVICE, device.trim()); } catch { /* storage blocked */ }
          setLastDevice(device.trim());
        }
        setLabel("");
        setValue("");
        setUnit("");
      }
      queryClient.invalidateQueries({ queryKey: ["icu-flow-sheet"] });
      onRecorded?.(result);
    },
    onError: () => setNotice(""),
  });
  // UX-24: the server's own validation message, shown as written, next to the field it is about.
  const serverMessage = record.error instanceof Error ? record.error.message : "";
  const serverField = /needs a unit/i.test(serverMessage) ? "unit" : /\bvalue\b/i.test(serverMessage) ? "value" : serverMessage ? "other" : "";
  const edit = <T,>(set: (v: T) => void) => (v: T) => { if (record.isError) record.reset(); set(v); };

  if (!allowed) return null;

  const body: ReadingBody = {
    category,
    label,
    value,
    unit,
    device,
    recorded_at: recordedAt.length === 16 ? `${recordedAt}:00` : recordedAt,
    ...(encounterId ? { encounter_id: encounterId } : {}),
  };

  return (
    <Panel title="Record a reading" sub="Each value is saved with its unit, device and time. Nothing is estimated.">
      <div className="panel-body" data-entry-form>
        <div className="icu-form">
          <label className="form-field">
            <span className="field-label">Type</span>
            <select className="select" value={category} onChange={(e) => setCategory(e.target.value as ReadingCategory)}>
              {READING_CATEGORIES.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </label>
          <label className="form-field">
            <span className="field-label">What was measured</span>
            <input className="input" data-quick="reading" value={label} aria-describedby="icu-label-eg" onChange={(e) => setLabel(e.target.value)} />
            <span className="field-example" id="icu-label-eg">For example: Heart rate</span>
          </label>
          <div className="value-unit" role="group" aria-label="Value and unit">
            <label className="form-field">
              <span className="field-label">Value</span>
              <input className="input" value={value} inputMode={NUMBER_ENTRY.has(category) ? "decimal" : "text"}
                aria-invalid={serverField === "value" || undefined} aria-describedby={serverField === "value" ? "icu-value-err" : undefined}
                onChange={(e) => edit(setValue)(e.target.value)} />
              {serverField === "value" ? <span className="field-error" id="icu-value-err" role="alert">{serverMessage}</span> : null}
            </label>
            <label className="form-field">
              <span className="field-label">Unit{needsUnit(value) ? " (required)" : ""}</span>
              <input className="input" value={unit} aria-invalid={serverField === "unit" || undefined}
                aria-describedby={serverField === "unit" ? "icu-unit-eg icu-unit-err" : "icu-unit-eg"} onChange={(e) => edit(setUnit)(e.target.value)} />
              <span className="field-example" id="icu-unit-eg">For example: bpm</span>
              {serverField === "unit" ? <span className="field-error" id="icu-unit-err" role="alert">{serverMessage}</span> : null}
            </label>
          </div>
          <label className="form-field">
            <span className="field-label">Device</span>
            <input className="input" value={device} aria-describedby="icu-device-eg" onChange={(e) => setDevice(e.target.value)} />
            <span className="field-example" id="icu-device-eg">For example: Bedside monitor</span>
            {lastDevice && device !== lastDevice ? (
              <button type="button" className="btn btn-sm btn-ghost inline-action" onClick={() => setDevice(lastDevice)}>Use your last entry: {lastDevice}</button>
            ) : null}
          </label>
          <label className="form-field">
            <span className="field-label">Time</span>
            <input className="input" type="datetime-local" value={recordedAt} onChange={(e) => setRecordedAt(e.target.value)} />
            <button type="button" className="btn btn-sm btn-ghost inline-action" onClick={() => setRecordedAt(nowLocal())}>Now</button>
          </label>
        </div>
        <div className="button-row mt-3">
          <button
            className="btn btn-primary"
            data-save
            disabled={!readingOk({ label, value, unit, recorded_at: recordedAt }) || record.isPending}
            aria-busy={record.isPending || undefined}
            onClick={() => record.mutate(body)}
          >
            {record.isPending ? <span className="spinner" /> : null}
            Record
          </button>
          {notice && DEMO_MODE ? <span className="small muted" role="status">{notice}</span> : null}
          {serverField === "other" ? <span className="field-error" role="alert">{serverMessage}</span> : null}
        </div>
      </div>
    </Panel>
  );
}
