/** GET /api/my-work: the signed-in clinician's work across every patient. A part is absent when the role has no permission for it. */
export type WorkPlace = { patient_id: string; patient_name: string; mrn: string; ward: string | null; bed: string | null };

export type WorkTask = WorkPlace & {
  id: string; title: string; status: string; priority: string; category: string; due_at: string | null;
  is_overdue: boolean; escalation_level: number; assignee_role: string | null; assigned_to: string | null;
};
export type WorkAlert = WorkPlace & { id: string; severity: string; title: string; rule_id: string; can_acknowledge: boolean };
export type WorkDraft = WorkPlace & { id: string; feature: string; status: string };
export type WorkLab = WorkPlace & { event_id: string; name: string; value: string | number | null; unit: string; flag: string };
export type WorkReport = WorkPlace & { id: string; filename: string | null; ocr_status: string };

export type MyWork = {
  as_of: string;
  day_start: string;
  day_end: string;
  tasks: WorkTask[];
  alerts: WorkAlert[];
  drafts?: WorkDraft[];
  labs?: WorkLab[];
  reports?: WorkReport[];
  discharges?: WorkPlace[];
  doses_today?: number;
};

/** One row of GET /hospital/patients (every role may read it). */
export type PatientInCare = {
  patient_id: string; name: string; mrn: string; ward: string | null; bed: string | null; encounter_status: string;
  open_alerts: number; critical_alerts: number; overdue_tasks: number; browsable?: boolean;
};
