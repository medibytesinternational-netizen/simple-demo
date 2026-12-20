import { useState } from "react";
import type { AppRole } from "./roles";
import { useDialog } from "./ui/useDialog";

/** UX-33: the optional first-use tour. Four steps per role, skippable, replayed from the Workspace menu. The preference lives in this browser only (localStorage), per user. */
const SHARED_START = [
  { title: "Find anything fast", text: "Press Ctrl+K to search patients, pages and quick actions. Patients you opened earlier in this session are listed first." },
  { title: "Know which patient you are in", text: "On a patient page the strip at the top shows the name, MRN, ward and bed, allergies and status. The breadcrumb takes you back to the Patient list." },
];
const SHARED_END = { title: "Shortcuts and colours", text: "Press ? for the keyboard shortcuts. Sidebar badges: red is open alerts, blue is items to review, orange is overdue tasks. Hover a badge for its meaning." };
const ROLE_STEP: Record<AppRole, { title: string; text: string }> = {
  senior: { title: "Your sign-off queue", text: "The dashboard lists critical alerts to acknowledge, reports to confirm and drafts to approve. Each button names the page it opens. Approving and signing always stay on their own buttons." },
  junior: { title: "My Work", text: "My Work lists your tasks, the alerts you can acknowledge and results to review. A senior doctor approves drafts and signs discharges." },
  nurse: { title: "My Shift", text: "My Shift lists your nursing tasks, alerts to check and patients by ward. Record a dose or a reading from the patient's row." },
  admin: { title: "Hospital overview", text: "The dashboard shows hospital-wide counts. The sidebar opens activity, staff, performance, credits and the audit log." },
};

const key = (userId: string) => `mb.tour.${userId}`;
export const tourSeen = (userId: string) => { try { return window.localStorage.getItem(key(userId)) === "1"; } catch { return true; } };
const markSeen = (userId: string) => { try { window.localStorage.setItem(key(userId), "1"); } catch { /* storage blocked */ } };

export function Tour({ role, userId, onClose }: { role: AppRole; userId: string; onClose: () => void }) {
  const steps = [...SHARED_START, ROLE_STEP[role], SHARED_END];
  const [step, setStep] = useState(0);
  const finish = () => { markSeen(userId); onClose(); };
  const ref = useDialog<HTMLDivElement>(finish, { initialFocus: "[data-tour-next]" });
  const last = step === steps.length - 1;
  return (
    <div className="sc-backdrop">
      <div ref={ref} className="sc-panel tour-panel" role="dialog" aria-modal="true" aria-label="Welcome tour" tabIndex={-1}>
        <p className="small muted" role="status">Step {step + 1} of {steps.length}</p>
        <h2 className="tour-title">{steps[step].title}</h2>
        <p>{steps[step].text}</p>
        <div className="button-row">
          {step > 0 ? <button type="button" className="btn btn-sm" onClick={() => setStep(step - 1)}>Back</button> : null}
          <button type="button" className="btn btn-sm btn-primary" data-tour-next onClick={() => (last ? finish() : setStep(step + 1))}>{last ? "Done" : "Next"}</button>
          {last ? null : <button type="button" className="btn btn-sm btn-ghost" onClick={finish}>Skip tour</button>}
        </div>
        <p className="small muted">You can replay this from the ... menu at the top right (Workspace settings).</p>
      </div>
    </div>
  );
}
