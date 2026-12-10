import { useState } from "react";
import { DraftReview } from "../../components/DraftReview";
import { EvidenceChip } from "../../components/Evidence";
import { Icon } from "../../components/icons";
import {
  Banner,
  DataTable,
  Disclosure,
  EmptyState,
  Panel,
  Pill,
  Skeleton,
  SummaryPanel,
  Toolbar,
  type SummaryItem,
} from "../../components/ui";
import type { ClaimPrep, Draft } from "../../types";
import { GAP_TERMS, inr, statusLabel } from "../revenue/terms";
import { ContradictionList } from "./ContradictionList";
import { openReviewCopy } from "./openReviewCopy";
import { TpaState } from "./TpaState";
import type { F12Contradiction } from "./types";
import { formatHospitalDateTime } from "../../dates";

type BilledItem = ClaimPrep["billed_items"][number];
type UnderbilledItem = ClaimPrep["underbilled_items"][number];
type UnbilledItem = ClaimPrep["unbilled_procedures"][number];
type UnsupportedItem = ClaimPrep["unsupported_items"][number];
type PreparedReview = { id: string; status: string };

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/**
 * The reasons behind the claim status, using the same rule as the server:
 * conflicts mean "Needs clarification"; missing documents or charges with no record mean "On hold".
 */
function statusReasons(data: ClaimPrep) {
  const blockers: string[] = [];
  if (data.contradictions.length) blockers.push(`${plural(data.contradictions.length, "conflict", "conflicts")} between records to resolve`);
  if (data.missing_documents.length) {
    blockers.push(`${plural(data.missing_documents.length, "required document", "required documents")} missing: ${data.missing_documents.map((d) => d.label).join(", ")}`);
  }
  if (data.unsupported_items.length) blockers.push(`${plural(data.unsupported_items.length, "charge", "charges")} with no supporting service record`);
  const alsoCheck: string[] = [];
  if (data.unbilled_procedures.length) alsoCheck.push(`${plural(data.unbilled_procedures.length, "service", "services")} not included in the bill`);
  if (data.underbilled_items.length) alsoCheck.push(`${plural(data.underbilled_items.length, "charge", "charges")} lower than expected`);
  let next = "A person can now review the claim pack.";
  if (data.contradictions.length) next = "Start with the conflicts between records, below. Correct or confirm each record.";
  else if (data.missing_documents.length) next = "Add the missing documents listed under Required documents.";
  else if (data.unsupported_items.length) next = "Attach a service record for each charge that has none, or remove the charge.";
  return { blockers, alsoCheck, next };
}

function StatusBanner({ data }: { data: ClaimPrep }) {
  const { blockers, alsoCheck, next } = statusReasons(data);
  const ready = data.status === "review_ready";
  // Not-ready states use a calm amber style; the wording and the status itself are unchanged.
  const tone = ready ? "success" : "warning";
  return (
    <div className={`cr-status cr-status-${ready ? "ready" : "attention"}`}>
      <Banner tone={tone} role="status" title={<>Claim status: {statusLabel(data.status)}</>}>
        {ready ? (
          <p className="cr-status-line">All required documents are present, every charge has a supporting record and no records conflict.</p>
        ) : (
          <>
            <p className="cr-status-line">This claim is not ready for review because of:</p>
            <ul className="cr-reasons">
              {blockers.map((reason) => <li key={reason}>{reason}</li>)}
            </ul>
          </>
        )}
        <p className="cr-status-line cr-next-step"><strong>Next step:</strong> {next}</p>
        {alsoCheck.length ? (
          <p className="cr-status-line cr-also small">Also worth checking (does not hold up the review): {alsoCheck.join("; ")}.</p>
        ) : null}
        <p className="cr-status-line cr-insurer small">Nothing is sent to the insurer from this page.</p>
      </Banner>
    </div>
  );
}

export function ClaimReviewView({
  data,
  isLoading,
  isError,
  errorMessage,
  onRetry,
  canWork,
  preparing,
  prepared,
  prepareError,
  onPrepare,
  explaining,
  explained,
  explainError,
  onExplain,
  draft,
}: {
  data?: ClaimPrep;
  isLoading: boolean;
  isError: boolean;
  errorMessage?: string;
  onRetry: () => void;
  canWork: boolean;
  preparing: boolean;
  prepared?: PreparedReview | null;
  prepareError?: string | null;
  onPrepare: () => void;
  explaining: boolean;
  explained: boolean;
  explainError?: string | null;
  onExplain: () => void;
  draft?: Draft;
}) {
  const [copyError, setCopyError] = useState<string | null>(null);
  const [opening, setOpening] = useState(false);
  const openCopy = async () => {
    setCopyError(null);
    setOpening(true);
    try {
      await openReviewCopy();
    } catch (error) {
      setCopyError((error as Error).message);
    } finally {
      setOpening(false);
    }
  };

  // A failed background refresh keeps the claim already on screen; only a first load that fails replaces the page.
  if (isError && !data) {
    return (
      <Banner
        tone="danger"
        role="alert"
        title="The claim review could not be loaded"
        actions={<button className="btn btn-sm" onClick={onRetry}>Try again</button>}
      >
        This patient's claim review could not be loaded. Nothing was changed. Try again, and if it keeps failing, contact support.
        {errorMessage ? <div className="small muted lk-error-detail">Technical detail: {errorMessage}</div> : null}
      </Banner>
    );
  }

  const pendingValue = <span className="sk rev-sk" aria-label="Loading" />;
  const missingCount = data?.missing_documents.length ?? 0;
  const conflictCount = data?.contradictions.length ?? 0;
  const presentCount = data ? data.required_documents.length - missingCount : 0;
  const tpaBlocked = data?.tpa_review.status === "needs_clarification";

  const summaryItems: SummaryItem[] = [
    {
      label: "Bill total",
      value: data ? inr(data.total_amount) : pendingValue,
      note: data ? `${plural(data.billed_items.length, "charge", "charges")} · expected ${inr(data.expected_total_amount)}` : "Loading the bill",
      share: data && data.expected_total_amount ? data.total_amount / data.expected_total_amount : undefined,
    },
    {
      label: "Missing documents",
      value: data ? missingCount : pendingValue,
      tone: data ? (missingCount ? "critical" : "success") : undefined,
      note: data ? (missingCount ? "Must be added before review" : "All present") : undefined,
    },
    {
      label: "Charged less than expected",
      value: data ? inr(data.underbilled_amount) : pendingValue,
      tone: data?.underbilled_items.length ? "warning" : undefined,
      note: data ? `${plural(data.underbilled_items.length, "charge", "charges")} below the expected amount` : undefined,
    },
    {
      label: "Record conflicts",
      value: data ? conflictCount : pendingValue,
      tone: data ? (conflictCount ? "critical" : "success") : undefined,
      note: data ? (
        tpaBlocked ? (
          <span className="rev-tpa-note">
            Insurer review <Pill tone="critical">{statusLabel(data.tpa_review.status)}</Pill>
          </span>
        ) : "No conflicts to resolve"
      ) : undefined,
    },
  ];

  return (
    <>
      {isError ? (
        <Banner tone="warning" role="alert" title="This claim review could not be refreshed" actions={<button className="btn btn-sm" onClick={onRetry}>Try again</button>}>
          The figures below are from the last successful load and may be out of date.
          {errorMessage ? <div className="small muted lk-error-detail">Technical detail: {errorMessage}</div> : null}
        </Banner>
      ) : null}
      {data ? <StatusBanner data={data} /> : null}

      <SummaryPanel id="revenue-claim" title="Claim at a glance" items={summaryItems} />

      <Toolbar bare label="Claim review actions">
        {canWork ? (
          <button className="btn btn-primary" onClick={onPrepare} disabled={preparing || !data} aria-busy={preparing || undefined}>
            {preparing ? <><span className="spinner" /> Preparing…</> : "Prepare review pack"}
          </button>
        ) : null}
        <button className="btn" onClick={() => void openCopy()} disabled={opening} aria-busy={opening || undefined}>
          <Icon name="link" size={15} />
          {opening ? "Opening…" : "Open review copy"}
        </button>
        {canWork ? (
          <button className="btn" onClick={onExplain} disabled={explaining || !data} aria-busy={explaining || undefined}>
            {explaining ? <><span className="spinner" /> Writing summary…</> : <><Icon name="spark" size={15} /> Write review summary</>}
          </button>
        ) : null}
      </Toolbar>
      <p className="small muted cr-help">
        {canWork
          ? "Prepare review pack saves a review record with the current status. Open review copy opens a printable copy in a new tab. Write review summary drafts a short note for a doctor to check and sign. None of these sends anything to the insurer."
          : "You can view this claim review and open the review copy. Only Admin can prepare the review pack or write a review summary."}
      </p>

      {prepareError ? <Banner tone="danger" role="alert" title="The review pack could not be prepared">{prepareError}</Banner> : null}
      {explainError ? <Banner tone="danger" role="alert" title="The review summary could not be written">{explainError}</Banner> : null}
      {copyError ? <Banner tone="danger" role="alert" title="The review copy could not be opened">{copyError} Nothing was changed. Try again.</Banner> : null}
      {prepared ? (
        <Banner tone="success" role="status" title="Review pack prepared">
          Saved as review {prepared.id} with the status "{statusLabel(prepared.status)}". Nothing was sent to the insurer.
        </Banner>
      ) : null}
      {explained ? (
        <Banner tone="success" role="status" title="Review summary written">
          The draft summary is shown in the side panel. A doctor must check and sign it before it is used.
        </Banner>
      ) : null}

      <div className="with-rail">
        <div className="rev-main">
          <h2 className="cr-section">Must be resolved before review</h2>

          <Panel
            title="Conflicts between records"
            sub="Places where two records say different things. A person must check which is correct."
            actions={data ? <Pill tone={conflictCount ? "critical" : "success"}>{conflictCount ? `${conflictCount} to resolve` : "None"}</Pill> : null}
            padded
          >
            {isLoading ? <Skeleton count={3} /> : <ContradictionList items={(data?.contradictions || []) as F12Contradiction[]} />}
          </Panel>

          <Panel
            title="Required documents"
            sub={data ? `${presentCount} of ${data.required_documents.length} present` : "Checking documents"}
            actions={data ? <Pill tone={missingCount ? "critical" : "success"}>{missingCount ? `${missingCount} missing` : "All present"}</Pill> : null}
            padded
          >
            {isLoading ? <Skeleton count={4} /> : (
              <div className="checklist">
                {data?.required_documents.map((item) => (
                  <div className="check-row" key={item.key}>
                    <span className={`check-mark ${item.present ? "ok" : "bad"}`} aria-hidden="true">
                      <Icon name={item.present ? "check" : "alert"} size={13} />
                    </span>
                    <span className="check-label">{item.label}</span>
                    <Pill tone={item.present ? "success" : "critical"}>{item.present ? "Present" : "Missing"}</Pill>
                    {item.evidence_event_ids.length ? <EvidenceChip eventIds={item.evidence_event_ids} label="Source" /> : null}
                  </div>
                ))}
              </div>
            )}
          </Panel>

          <Panel
            className="cr-gap cr-tone-critical"
            title={GAP_TERMS.no_record.title}
            sub={GAP_TERMS.no_record.meaning}
            actions={data ? <Pill tone={data.unsupported_items.length ? "critical" : "neutral"}>{data.unsupported_items.length}</Pill> : null}
          >
            {data?.unsupported_items.length ? <p className="cr-next"><strong>What to do:</strong> {GAP_TERMS.no_record.action}</p> : null}
            <DataTable<UnsupportedItem>
              caption={GAP_TERMS.no_record.title}
              rows={data?.unsupported_items || []}
              rowKey={(item) => item.id}
              loading={isLoading}
              empty={<EmptyState icon="check" title="None found">Every charge has a supporting service record.</EmptyState>}
              columns={[
                {
                  key: "item",
                  header: "Charge",
                  sort: (item) => item.description,
                  cell: (item) => (
                    <>
                      <div className="cell-strong">{item.description}</div>
                      <div className="cell-sub">Billing code {item.code}</div>
                    </>
                  ),
                },
                { key: "amount", header: "Amount", align: "right", sort: (item) => item.amount, cell: (item) => inr(item.amount) },
                {
                  key: "source",
                  header: "Bill source",
                  cell: (item) => (item.evidence_event_ids?.length ? <EvidenceChip eventIds={item.evidence_event_ids} label="Bill" /> : null),
                },
              ]}
            />
          </Panel>

          <h2 className="cr-section">Worth checking (does not hold up the review)</h2>

          <div className="split-even">
            <Panel
              className="cr-gap cr-tone-warning"
              title={GAP_TERMS.not_billed.title}
              sub="Found in the care record, with no bill line for its tariff code."
              actions={data ? <Pill tone={data.unbilled_procedures.length ? "warning" : "neutral"}>{data.unbilled_procedures.length}</Pill> : null}
            >
              {data?.unbilled_procedures.length ? <p className="cr-next"><strong>What to do:</strong> {GAP_TERMS.not_billed.action}</p> : null}
              <DataTable<UnbilledItem>
                caption={GAP_TERMS.not_billed.title}
                rows={data?.unbilled_procedures || []}
                rowKey={(item) => item.event_id}
                loading={isLoading}
                empty={<EmptyState icon="check" title="None found">Every recorded service has a bill line.</EmptyState>}
                columns={[
                  {
                    key: "procedure",
                    header: "Service",
                    sort: (item) => item.procedure,
                    cell: (item) => (
                      <>
                        <div className="cell-strong">{item.procedure}</div>
                        <div className="cell-sub">Billing code {item.code || "not set"}</div>
                      </>
                    ),
                  },
                  { key: "source", header: "Care record", cell: (item) => <EvidenceChip eventIds={item.evidence_event_ids} label="Source" /> },
                ]}
              />
            </Panel>

            <Panel
              className="cr-gap cr-tone-warning"
              title={GAP_TERMS.charged_less.title}
              sub="The bill line's amount is below the tariff price for what was recorded."
              actions={data ? <Pill tone={data.underbilled_items.length ? "warning" : "neutral"}>{data.underbilled_items.length}</Pill> : null}
            >
              {data?.underbilled_items.length ? <p className="cr-next"><strong>What to do:</strong> {GAP_TERMS.charged_less.action}</p> : null}
              <DataTable<UnderbilledItem>
                caption={GAP_TERMS.charged_less.title}
                rows={data?.underbilled_items || []}
                rowKey={(item) => item.id}
                loading={isLoading}
                empty={<EmptyState icon="check" title="None found">Every charge meets its expected amount.</EmptyState>}
                columns={[
                  {
                    key: "item",
                    header: "Charge",
                    sort: (item) => item.description,
                    cell: (item) => (
                      <>
                        <div className="cell-strong">{item.description}</div>
                        <div className="cell-sub">Billing code {item.code}</div>
                      </>
                    ),
                  },
                  { key: "billed", header: "Charged", align: "right", sort: (item) => item.billed_amount, cell: (item) => inr(item.billed_amount) },
                  { key: "expected", header: "Expected", align: "right", sort: (item) => item.expected_amount, cell: (item) => inr(item.expected_amount) },
                  {
                    key: "variance",
                    header: "Difference",
                    align: "right",
                    sort: (item) => item.variance,
                    cell: (item) => <Pill tone="warning">{inr(item.variance)} less</Pill>,
                  },
                  { key: "source", header: "Bill source", cell: (item) => <EvidenceChip eventIds={item.evidence_event_ids} label="Bill" /> },
                ]}
              />
            </Panel>
          </div>

          <h2 className="cr-section">The bill</h2>

          <Panel title="Patient bill" sub="Every charge on this stay's bill, with its supporting record">
            <DataTable<BilledItem>
              caption="Patient bill"
              rows={data?.billed_items || []}
              rowKey={(item) => item.id}
              loading={isLoading}
              empty={<EmptyState icon="billing" title="No charges yet">This stay's bill has no charges yet.</EmptyState>}
              columns={[
                { key: "code", header: "Billing code", sort: (item) => item.code, cell: (item) => <span className="mono small">{item.code}</span> },
                { key: "description", header: "Charge", sort: (item) => item.description, cell: (item) => item.description },
                { key: "amount", header: "Amount", align: "right", sort: (item) => item.amount, cell: (item) => inr(item.amount) },
                {
                  key: "documentation",
                  header: "Service record",
                  cell: (item) =>
                    item.documentation_event_ids.length ? (
                      <EvidenceChip eventIds={item.documentation_event_ids} label="Has record" />
                    ) : (
                      <Pill tone="critical" icon="alert">No record</Pill>
                    ),
                },
              ]}
            />
          </Panel>
        </div>

        <aside className="rail" aria-label="Review status and summary">
          {draft ? <DraftReview draft={draft} /> : (
            <Panel>
              <EmptyState icon="spark" title="No review summary yet">
                Write review summary turns the checks on this page into a short draft note. A doctor checks, edits and signs it.
              </EmptyState>
            </Panel>
          )}

          <TpaState claim={data} />

          {data?.reviews?.length ? (
            <Panel title="Saved review records" sub="Created each time the review pack is prepared" count={data.reviews.length} padded>
              <div className="checklist">
                {data.reviews.slice(0, 4).map((review) => (
                  <div className="check-row" key={review.id}>
                    <span className="check-label">
                      <span className="mono small">{review.id}</span>
                      {review.prepared_at ? <span className="small muted cr-when"> · {formatHospitalDateTime(review.prepared_at, "en-IN", { dateStyle: "medium", timeStyle: "short" })}</span> : null}
                    </span>
                    <Pill tone={review.status === "review_ready" ? "success" : "warning"}>{statusLabel(review.status)}</Pill>
                  </div>
                ))}
              </div>
              {data.reviews.length > 4 ? <div className="small muted mt-1">Showing the latest 4.</div> : null}
            </Panel>
          ) : null}

          <Panel title="Recorded procedures" count={data?.documented_procedures.length || 0} padded>
            {data?.documented_procedures.length ? (
              <div className="checklist">
                {data.documented_procedures.map((item) => (
                  <div className="check-row" key={item.event_id}>
                    <span className="check-label">{item.procedure}</span>
                    <span className="mono small muted">{item.code}</span>
                    <EvidenceChip eventIds={item.evidence_event_ids} label="Source" />
                  </div>
                ))}
              </div>
            ) : isLoading ? <Skeleton count={3} /> : <div className="small muted">No procedures recorded for this stay.</div>}
          </Panel>

          <Disclosure title="How this check works">
            <div className="lk-help">
              <p>The claim is <strong>ready for review</strong> only when all of these are true:</p>
              <ul>
                <li>Every required document is present.</li>
                <li>Every charge has a supporting service record.</li>
                <li>No two records disagree.</li>
              </ul>
              <p>Conflicts mean <strong>Needs clarification</strong>. Missing documents or charges with no record mean <strong>On hold</strong>.</p>
              <p>Services not in the bill and charges lower than expected are shown so they can be fixed, but they do not hold up the review.</p>
            </div>
          </Disclosure>
          <Disclosure title="Why totals can differ from Revenue leakage">
            <p className="lk-help">
              This page finds services missing from the bill by their name, and compares each charge with the expected amount written on the bill.
              Revenue leakage matches services by billing code and prices them from the hospital price list. Because the rules are different, the two pages can list different items and totals.
            </p>
          </Disclosure>
        </aside>
      </div>
    </>
  );
}
