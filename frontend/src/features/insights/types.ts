// Response shapes of GET /api/insights/* (backend/app/routes/insights.py).

export type Period = "today" | "7d" | "30d" | "all";
export type HealthStatus = "green" | "amber" | "red" | "not_set" | "no_data";

export type InsightWindow = {
  period: Period;
  start: string;
  end: string;
  /** null for All time: there is no previous period. */
  previous_start: string | null;
  previous_end: string | null;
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
  basis?: "measured" | "derived";
  /** Words shown instead of the number (HMIS link: Connected / Not connected / Sync failed). */
  display?: string;
  status?: HealthStatus;
  /** The target in words; null = Target not set. */
  target?: Target | null;
  /** What the indicator counts, for "What is this?". */
  counts?: string;
};

export type Target = { green: string; amber: string; red: string };

export type Health = {
  indicators: number;
  measured: number;
  green: number;
  amber: number;
  red: number;
  not_set: number;
  no_data: number;
  targets_set: boolean;
  provisional: boolean;
  targets_note: string | null;
};

export type SeriesPoint = { day: string; current: number | null; previous_day: string | null; previous: number | null };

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
  /** false for All time: no previous period. */
  compare?: boolean;
  /** Which way is an improvement, for the arrow colour; "" = neither. */
  better?: "up" | "down" | "";
  /** "discharges", for "4 discharges" in the chart tooltip. */
  noun?: string;
  not_ward_specific?: boolean;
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
  critical_alerts_raised: number;
  on_time_rate: number | null;
  in_care: number;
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
  // Fields only some lists carry.
  open_for?: string;
  overdue_by?: string;
  escalation_level?: number;
  age?: string;
  days_admitted?: number;
  admitted_at?: string | null;
  missing?: string[];
  warnings?: string[];
  ready?: boolean;
  gap?: number;
  findings?: number;
  top_item?: string | null;
  top_amount?: number | null;
  attempts?: number;
};

export type HmisLink = {
  configured: boolean;
  host: string;
  last_sync_at: string | null;
  last_sync_status: string | null;
  last_sync_ago: string | null;
  last_sync: { created: number; skipped: number; errors: number } | null;
  queued: number;
  failed: number;
  not_configured: number;
  banner: string;
};

export type RecordPage = {
  kind: string;
  total: number;
  offset: number;
  limit: number;
  next_offset: number | null;
  records: InsightRecord[];
  /** Discharge blockers: blocked/started. Revenue at risk: amount/findings/stays. HMIS link: the connection. */
  summary?: (Partial<{ blocked: number; started: number; amount: number; findings: number; stays: number }> & Partial<HmisLink>) | null;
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

/** /insights/claims: claim review packs prepared per day. Deductions are not recorded, so always null with a reason. */
export type ClaimCounts = {
  as_of: string;
  window: InsightWindow;
  claims: number;
  claims_previous: number;
  change: number | null;
  change_pct: number | null;
  no_previous: boolean;
  series: SeriesPoint[];
  deductions: number | null;
  deductions_reason: string;
};
