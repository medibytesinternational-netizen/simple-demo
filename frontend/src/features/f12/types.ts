import type { ClaimPrep } from "../../types";
import { statusLabel } from "../revenue/terms";

/** One source behind a contradiction: the event, and the sentence quoted from it. */
export type ContradictionEvidence = {
  event_id: string;
  type: string;
  title: string;
  quote: string;
};

export type F12Contradiction = ClaimPrep["contradictions"][number] & {
  evidence?: ContradictionEvidence[];
};

export type F12TpaReview = ClaimPrep["tpa_review"] & {
  evidence_event_ids?: string[];
};

/** Claim and insurer (TPA) review states in plain words, e.g. "Needs clarification". */
export function tpaLabel(status: string | undefined): string {
  return statusLabel(status);
}

const CONFLICT_KINDS: Record<string, string> = {
  clinical_record: "Care notes disagree",
  medication: "Medicine records disagree",
  billing_documentation: "Charge has weak support",
};

/** What kind of record conflict this is, in plain words. Unknown kinds fall back to readable text. */
export function conflictKindLabel(kind: string): string {
  return CONFLICT_KINDS[kind] || kind.replaceAll("_", " ");
}
