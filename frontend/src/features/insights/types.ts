// Response shapes of GET /api/insights/* (backend/app/routes/insights.py).

export type Period = "today" | "7d" | "30d";
export type HealthStatus = "green" | "amber" | "red" | "not_set" | "no_data";

export type InsightWindow = {
  period: Period;
  start: string;
  end: string;
  previous_start: string;
  previous_end: string;
  days: string[];
};

export type Tile = {
  key: string;
  label: string;
  value: number | null;
  unit?: string;
  note?: string;
  label_note?: string;
  reason?: string | null;
  breakdown?: Record<string, number>;
  status?: HealthStatus;
  target?: { green_max: number; amber_max: number } | null;
};

export type Health = {
  indicators: number;
  measured: number;
  green: number;
  amber: number;
  red: number;
  not_set: number;
  no_data: number;
  targets_set: boolean;
};

export type SeriesPoint = { day: string; current: number | null; previous_day: string; previous: number | null };

export type MetricSummary = {
  key: string;
  label: string;
  basis: "measured" | "derived";
  unit: string;
  current: number | null;
  previous: number | null;
  change: number | null;
  change_pct: number | null;
  no_previous: boolean;
  reason?: string;
  series?: SeriesPoint[];
};

export type Overview = {
  as_of: string;
  window: InsightWindow;
  filters: { wards: string[]; visits: string[] };
  tiles: Tile[];
  health: Health;
  cards: MetricSummary[];
};

export type WardRow = {
  ward: string;
  admissions: number;
  discharges: number;
  in_care: number;
  notes_signed: number;
  alerts_raised: number;
  tasks_completed: number;
};

export type Comparison = {
  as_of: string;
  window: InsightWindow;
  metrics: MetricSummary[];
  wards: WardRow[];
  occupancy: Record<string, number>;
};

export type InsightRecord = {
  id: string;
  patient_id: string | null;
  patient_name: string | null;
  mrn: string | null;
  ward: string | null;
  bed: string | null;
  visit: string | null;
  browsable: boolean;
  title: string;
  detail: string;
  at: string | null;
  by: string;
  status: string;
  /** Draft records: the MediBytes feature (F1, F9, ...). */
  feature?: string;
};

export type RecordPage = {
  kind: string;
  total: number;
  offset: number;
  limit: number;
  next_offset: number | null;
  records: InsightRecord[];
};

export type StaffRow = {
  id: string;
  name: string;
  role: string;
  role_label: string;
  current_patients: number;
  patient_ids: string[];
  open_tasks: number;
};

export type Doctors = {
  as_of: string;
  window: InsightWindow;
  staff: StaffRow[];
  link_note: string;
  person?: {
    id: string;
    name: string;
    role_label: string;
    patients: InsightRecord[];
    open_tasks: InsightRecord[];
    awaiting_approval: InsightRecord[];
    notes_signed: InsightRecord[];
  };
};

export type Performance = {
  as_of: string;
  window: InsightWindow;
  filters: { wards: string[]; visits: string[] };
  notes: {
    generated: number;
    approved_unchanged: number;
    edited: number;
    rejected: number;
    pending: number;
    approval_rate: number | null;
    correction_rate: number | null;
    by_feature: { feature: string; label: string; generated: number; approved_unchanged: number; edited: number; rejected: number }[];
  };
  documents: {
    read: number;
    values_confirmed: number;
    values_typed: number;
    values_corrected: number | null;
    corrections_counted_from: string | null;
    corrections_reason: string | null;
  };
  safety: {
    rules: { rule_id: string; label: string; raised: number; dismissed: number; false_positive: number; false_positive_rate: number | null }[];
    contradictions: number;
    contradiction_rules: { rule_id: string; label: string }[];
  };
};

export type CreditUsage = {
  as_of: string;
  window: InsightWindow;
  balance: number;
  pack_size: number;
  used_total: number;
  bought_total: number;
  packs: number[];
  schedule: { operation: string; label: string; credits: number }[];
  used: number;
  used_previous: number;
  change: number | null;
  change_pct: number | null;
  no_previous: boolean;
  by_operation: { operation: string; label: string; feature: string | null; feature_label: string; count: number; credits: number }[];
  series: SeriesPoint[];
  history: { id: string; at: string; operation: string; feature: string; credits: number; balance_after: number; by: string; patient_name: string | null }[];
  history_since: string | null;
  notes: string[];
};
