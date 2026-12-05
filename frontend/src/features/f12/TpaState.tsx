import { EvidenceChip } from "../../components/Evidence";
import { Panel, Pill } from "../../components/ui";
import type { ClaimPrep } from "../../types";
import { tpaLabel, type F12TpaReview } from "./types";

/** Where the insurer (TPA) review stands: ready for a person, or held up by record conflicts. */
export function TpaState({ claim }: { claim?: ClaimPrep }) {
  const tpa = claim?.tpa_review as F12TpaReview | undefined;
  const blocked = tpa?.status === "needs_clarification";
  return (
    <Panel
      title="Insurer (TPA) review"
      sub="Nothing is sent to the insurer from this page"
      actions={claim ? <Pill tone={blocked ? "critical" : "success"} dot>{tpaLabel(tpa?.status)}</Pill> : null}
      padded
    >
      <div className="checklist">
        <div className="check-row">
          <span className="check-label">Claim status</span>
          <Pill>{claim ? tpaLabel(claim.status) : "Loading"}</Pill>
        </div>
        <div className="check-row">
          <span className="check-label">Record conflicts</span>
          <span className="mono small">{tpa?.contradiction_count ?? "–"}</span>
        </div>
        <div className="check-row">
          <span className="check-label">Missing documents</span>
          <span className="mono small">{claim?.missing_documents.length ?? "–"}</span>
        </div>
      </div>
      {claim && !blocked && claim.status !== "review_ready" ? (
        <p className="small muted mt-2">No record conflicts hold up the insurer review, but the claim itself is still {tpaLabel(claim.status).toLowerCase()}. See the claim status at the top of the page.</p>
      ) : null}
      {tpa?.evidence_event_ids?.length ? (
        <div className="mt-2">
          <EvidenceChip eventIds={tpa.evidence_event_ids} label="Sources" />
        </div>
      ) : null}
    </Panel>
  );
}
