/**
 * Plain-language billing terms shared by the two Revenue tabs (Claim review and Revenue leakage),
 * so both screens describe the same kind of problem with the same words.
 */

export type GapKind = "not_billed" | "charged_less" | "charged_more" | "no_record";

export const GAP_TERMS: Record<GapKind, { title: string; short: string; meaning: string; action: string; tone: "warning" | "critical" }> = {
  not_billed: {
    title: "Service not included in the bill",
    short: "Not in bill",
    meaning: "The service is recorded in the patient's care record, but there is no matching charge on the bill.",
    action: "Check the care record. If the service was given, ask the billing team to add the charge.",
    tone: "warning",
  },
  charged_less: {
    title: "Amount charged is lower than expected",
    short: "Charged less",
    meaning: "The amount on the bill is lower than the expected price for this service.",
    action: "Check the bill line and the price. Correct the bill if the lower amount is a mistake, such as a missed unit or an old price.",
    tone: "warning",
  },
  charged_more: {
    title: "More quantity charged than recorded",
    short: "Charged more",
    meaning: "The bill charges this service more times than the care record shows.",
    action: "Check whether every charged unit was given. Correct or remove the extra charge.",
    tone: "critical",
  },
  no_record: {
    title: "Charge has no supporting service record",
    short: "No record",
    meaning: "The charge is on the bill, but no care record shows that the service was given.",
    action: "Find and attach the record of the service, or remove the charge if the service was not given.",
    tone: "critical",
  },
};

export function inr(value: number | null | undefined): string {
  return `INR ${Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

/** Claim and insurer (TPA) review states, in plain words. */
const STATUS_LABELS: Record<string, string> = {
  review_ready: "Ready for review",
  ready_for_review: "Ready for review",
  on_hold: "On hold",
  needs_clarification: "Needs clarification",
};

export function statusLabel(status: string | null | undefined): string {
  if (!status) return "Unknown";
  return STATUS_LABELS[status] || status.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());
}
