import type { Readiness } from "./types";
import { warningCount } from "./types";
import { Icon } from "../../components/icons";
import { Banner, Pill } from "../../components/ui";
import { Link } from "react-router-dom";
import { ALL_ITEMS } from "../../components/modules";
import { canSee, currentRole } from "../../components/roles";

/** UX-32: each blocker links to the existing page that resolves it, only if this role may open that page. */
function Resolve({ page, label }: { page: string; label: string }) {
  const role = currentRole();
  const item = ALL_ITEMS.find((i) => i.id === page);
  return role && item && canSee(role, page) ? <Link className="btn btn-sm mt-2" to={item.to}>{label}</Link> : null;
}

/** Required document -> the page where it is written. The same pages the server's own progress checklist names (routes/progress.py).
 *  "procedure" has no page of its own there, so it gets no link rather than a guessed one. */
const DOCUMENT_PAGE: Record<string, string> = { consult_note: "consult", admission_note: "admission", round_note: "round", lab_result: "labs" };

export function ReadinessPanel({ readiness }: { readiness: Readiness | undefined }) {
  if (!readiness) return null;
  const missing = readiness.items.filter((item) => !item.present);
  const alerts = readiness.warnings.open_critical_alerts;
  const tasks = readiness.warnings.open_tasks;
  const differences = readiness.warnings.unresolved_medicine_differences ?? [];
  return (
    <div className="readiness">
      <ul className="checklist" aria-label="Required documentation">
        {readiness.items.map((item) => (
          <li className="check-row" key={item.key}>
            <span className={`check-mark ${item.present ? "ok" : "bad"}`} aria-hidden="true">
              <Icon name={item.present ? "check" : "alert"} size={13} />
            </span>
            <span className="check-label">{item.label}</span>
            {item.present
              ? <span className="check-source">{item.source}</span>
              : <Pill tone="critical">missing</Pill>}
          </li>
        ))}
      </ul>
      {missing.length ? (
        <Banner tone="warning" title="Missing documentation blocks discharge">
          A reason cannot replace it: {missing.map((item) => item.label).join(", ")}.
          <div className="flex flex-wrap gap-2">
            {missing.filter((item) => DOCUMENT_PAGE[item.key]).map((item) => (
              <Resolve key={item.key} page={DOCUMENT_PAGE[item.key]} label={`Open ${ALL_ITEMS.find((i) => i.id === DOCUMENT_PAGE[item.key])?.label ?? "page"}`} />
            ))}
          </div>
        </Banner>
      ) : null}
      {alerts.length ? (
        <Banner tone="warning" title={`Open critical alerts (${alerts.length})`}>
          <ul className="readiness-list">
            {alerts.map((alert) => <li key={alert.id}>{alert.title}</li>)}
          </ul>
          <Resolve page="alerts" label="Open clinical alerts" />
        </Banner>
      ) : null}
      {tasks.length ? (
        <Banner tone="warning" title={`Open tasks (${tasks.length}). They are escalated when you discharge.`}>
          <ul className="readiness-list">
            {tasks.map((task) => <li key={task.id}>{task.title}</li>)}
          </ul>
          <Resolve page="tasks" label="Open tasks" />
        </Banner>
      ) : null}
      {differences.length ? (
        <Banner tone="warning" title={`Medicine differences not yet decided (${differences.length})`}>
          <ul className="readiness-list">
            {differences.map((difference) => <li key={difference.id}>{difference.title}</li>)}
          </ul>
          <Resolve page="meds" label="Open medicine check" />
        </Banner>
      ) : null}
      {warningCount(readiness.warnings) ? (
        <p className="small muted readiness-note">Discharging past these needs a written reason of at least 10 characters. It is recorded in the audit trail.</p>
      ) : null}
    </div>
  );
}
