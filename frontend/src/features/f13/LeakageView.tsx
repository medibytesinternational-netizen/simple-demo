import { DraftReview } from "../../components/DraftReview";
import { EvidenceChip } from "../../components/Evidence";
import { Icon } from "../../components/icons";
import { Banner, Disclosure, EmptyState, Panel, Pill, Skeleton, SummaryPanel, type SummaryItem } from "../../components/ui";
import type { Draft, Leakage } from "../../types";
import { GAP_TERMS, inr, type GapKind } from "../revenue/terms";

type Finding = Leakage["findings"][number];

const GROUP_ORDER: GapKind[] = ["not_billed", "charged_less", "charged_more", "no_record"];

/** Which plain-language group a finding belongs to. The API's own classification is kept as is. */
export function gapKind(finding: Finding): GapKind {
  if (finding.kind === "quantity_mismatch") return finding.billing_status === "unsupported" ? "charged_more" : "charged_less";
  if (finding.billing_status === "unbilled") return "not_billed";
  if (finding.billing_status === "underbilled") return "charged_less";
  return "no_record";
}

const AS_PHRASES: Record<string, string> = {
  "as performed": "as performed",
  "as given": "as given",
  "as ordered (not confirmed as performed)": "as ordered (not yet confirmed as done)",
  "with a recorded specialist response": "with a specialist's reply",
  "as whole bed-days": "as days in a bed",
};

const unit = (f: Finding, n: number | null | undefined) =>
  f.service_kind === "bed_day" ? `${n} ${n === 1 ? "day" : "days"}` : `${n} ${n === 1 ? "time" : "times"}`;

const billLines = (f: Finding) => (f.evidence_refs || []).filter((r) => r.kind === "bill_line").map((r) => r.id);

/** Other findings about the same charge (same bill line, or the same billing code), listed in another group. */
function relatedKinds(finding: Finding, all: Finding[]): GapKind[] {
  const own = gapKind(finding);
  const lines = billLines(finding);
  const kinds = all
    .filter((other) => other.id !== finding.id && gapKind(other) !== own)
    .filter((other) => (lines.length && billLines(other).some((id) => lines.includes(id))) || (!!finding.code && other.code === finding.code))
    .map(gapKind);
  return [...new Set(kinds)];
}

/** One sentence that says, in plain words, why the finding is listed. */
function whyText(f: Finding, kind: GapKind): string {
  const as = AS_PHRASES[f.documented_as || ""] || f.documented_as || "";
  switch (kind) {
    case "not_billed":
      return f.documented_quantity
        ? `Recorded ${as} (${unit(f, f.documented_quantity)}), but the bill has no charge for it.`
        : "Recorded in the care record, but the bill has no charge for it.";
    case "charged_less":
      return f.billed_quantity != null && f.documented_quantity != null
        ? `Recorded ${unit(f, f.documented_quantity)}, but charged for ${unit(f, f.billed_quantity)}.`
        : `The bill charges ${inr(f.billed_amount)}, but the expected price is ${inr(f.expected_amount)}.`;
    case "charged_more":
      return `Recorded ${unit(f, f.documented_quantity)}, but charged for ${unit(f, f.billed_quantity)}.`;
    default:
      return `The bill charges ${inr(f.billed_amount)} for this, but no care record shows the service was given.`;
  }
}

function Figures({ finding, kind }: { finding: Finding; kind: GapKind }) {
  const rows: [string, string][] = [];
  if (finding.documented_quantity != null) rows.push(["Recorded in care record", unit(finding, finding.documented_quantity)]);
  if (kind === "no_record") rows.push(["Recorded in care record", "No record found"]);
  if (finding.billed_amount != null) {
    const qty = finding.billed_quantity != null && kind !== "not_billed" ? ` (${unit(finding, finding.billed_quantity)})` : "";
    rows.push(["Charged on bill", kind === "not_billed" ? "Not charged" : `${inr(finding.billed_amount)}${qty}`]);
  }
  if (finding.expected_amount != null) rows.push(["Expected price", inr(finding.expected_amount)]);
  if (finding.variance != null && finding.variance !== 0) {
    rows.push([finding.variance > 0 ? "Possible missed charge" : "Possible extra charge", inr(Math.abs(finding.variance))]);
  }
  if (!rows.length) return null;
  return (
    <dl className="lk-figures">
      {rows.map(([label, value]) => (
        <div key={label} className={label.startsWith("Possible") ? "lk-figure lk-figure-key" : "lk-figure"}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function FindingCard({ finding, all }: { finding: Finding; all: Finding[] }) {
  const kind = gapKind(finding);
  const related = relatedKinds(finding, all);
  return (
    <article className={`lk-finding lk-tone-${GAP_TERMS[kind].tone}`} aria-label={`${finding.procedure}: ${GAP_TERMS[kind].title}`}>
      <div className="lk-finding-head">
        <h4 className="lk-finding-title">{finding.procedure}</h4>
        <Pill tone={GAP_TERMS[kind].tone} icon={kind === "not_billed" || kind === "charged_less" ? "leakage" : "alert"}>
          {GAP_TERMS[kind].short}
        </Pill>
      </div>
      <p className="lk-why">{whyText(finding, kind)}</p>
      <Figures finding={finding} kind={kind} />
      {finding.service_kind === "bed_day" ? (
        <p className="lk-note">Days are counted up to the discharge date, or up to today while the patient is still admitted.</p>
      ) : null}
      {related.length ? (
        <p className="lk-note lk-note-link">
          <Icon name="link" size={13} /> The same charge is also listed under:{" "}
          {related.map((k) => `"${GAP_TERMS[k].title}"`).join(", ")}. Check both together.
        </p>
      ) : null}
      <Disclosure title="Details and sources">
        <div className="lk-details">
          {finding.code ? <div><span className="muted">Billing code:</span> <span className="mono">{finding.code}</span></div> : null}
          <div><span className="muted">Check result:</span> {finding.explanation}</div>
          {finding.evidence_event_ids.length ? (
            <div className="lk-sources"><span className="muted">Supporting records:</span> <EvidenceChip eventIds={finding.evidence_event_ids} /></div>
          ) : null}
        </div>
      </Disclosure>
    </article>
  );
}

export function LeakageView({
  data,
  isLoading,
  isError,
  errorMessage,
  onRetry,
  billLineCount,
  canWork,
  explaining,
  explainError,
  onExplain,
  draft,
}: {
  data?: Leakage;
  isLoading: boolean;
  isError: boolean;
  errorMessage?: string;
  onRetry: () => void;
  billLineCount?: number;
  canWork: boolean;
  explaining: boolean;
  explainError?: string | null;
  onExplain: () => void;
  draft?: Draft;
}) {
  const findings = data?.findings || [];
  const groups = GROUP_ORDER.map((kind) => ({
    kind,
    items: findings
      .filter((f) => gapKind(f) === kind)
      .sort((a, b) => Math.abs(b.variance ?? b.billed_amount ?? 0) - Math.abs(a.variance ?? a.billed_amount ?? 0)),
  }));
  const count = (kind: GapKind) => groups.find((g) => g.kind === kind)?.items.length || 0;
  const noRecordAmount = findings.filter((f) => gapKind(f) === "no_record").reduce((sum, f) => sum + (f.billed_amount || 0), 0);
  const extraAmount = findings.filter((f) => gapKind(f) === "charged_more").reduce((sum, f) => sum + Math.abs(f.variance || 0), 0);
  // Part of the API's total that comes from charges which also have no supporting record.
  const includedWithoutRecord = findings
    .filter((f) => gapKind(f) === "charged_less" && relatedKinds(f, findings).includes("no_record"))
    .reduce((sum, f) => sum + (f.variance || 0), 0);

  const missedCount = count("not_billed") + count("charged_less");
  // Older preview data has no leakage_amount; the item count then decides the tone.
  const missed = data?.leakage_amount ?? missedCount;

  const summaryItems: SummaryItem[] = [
    {
      label: "Possible missed charges",
      value: data?.leakage_amount != null ? inr(data.leakage_amount) : `${missedCount} items`,
      tone: missed > 0 ? "warning" : "success",
      note: includedWithoutRecord ? `Includes ${inr(includedWithoutRecord)} with no record` : "Not billed or charged too little",
    },
    { label: GAP_TERMS.not_billed.title, value: count("not_billed"), tone: count("not_billed") ? "warning" : "success", note: "No charge on the bill" },
    { label: GAP_TERMS.charged_less.title, value: count("charged_less"), tone: count("charged_less") ? "warning" : "success", note: "Below the expected price" },
    {
      label: GAP_TERMS.no_record.title,
      value: count("no_record"),
      tone: count("no_record") ? "critical" : "success",
      note: count("no_record") ? `${inr(noRecordAmount)} charged` : "All charges have a record",
    },
  ];
  if (count("charged_more")) {
    summaryItems.push({ label: GAP_TERMS.charged_more.title, value: count("charged_more"), tone: "critical", note: `${inr(extraAmount)} possibly extra` });
  }

  return (
    <div className="with-rail lk">
      <div className="rev-main">
        {isError && !data ? (
          <Banner
            tone="danger"
            role="alert"
            title="The billing check could not be loaded"
            actions={<button className="btn btn-sm" onClick={onRetry}>Try again</button>}
          >
            This patient's billing check could not be loaded. Nothing was changed. Try again, and if it keeps failing, contact support.
            {errorMessage ? <div className="small muted lk-error-detail">Technical detail: {errorMessage}</div> : null}
          </Banner>
        ) : isLoading || !data ? (
          <Panel title="Checking this stay's bill" padded>
            <p className="small muted lk-loading" role="status">Comparing the care record with the bill. This usually takes a few seconds.</p>
            <Skeleton variant="rows" count={3} />
          </Panel>
        ) : (
          <>
            {isError ? (
              <Banner tone="warning" role="alert" title="This billing check could not be refreshed" actions={<button className="btn btn-sm" onClick={onRetry}>Try again</button>}>
                The findings below are from the last successful load and may be out of date.
                {errorMessage ? <div className="small muted lk-error-detail">Technical detail: {errorMessage}</div> : null}
              </Banner>
            ) : null}
            {findings.length ? <SummaryPanel id="revenue-leakage" title="This stay at a glance" items={summaryItems} /> : null}

            {findings.length ? <div className="lk-actions">
              {canWork ? (
                <>
                  <button className="btn btn-primary" onClick={onExplain} disabled={explaining} aria-busy={explaining || undefined}>
                    {explaining ? <><span className="spinner" /> Writing summary…</> : <><Icon name="spark" size={15} /> Write review summary</>}
                  </button>
                  <span className="small muted">Creates a draft summary of these findings for a doctor to check and sign. It does not change the bill.</span>
                </>
              ) : (
                <span className="small muted">You can view these findings. Only Admin can write a review summary.</span>
              )}
            </div> : null}
            {explainError ? <Banner tone="danger" role="alert" title="The review summary could not be written">{explainError}</Banner> : null}

            {findings.length === 0 ? (
              <Panel padded>
                {billLineCount === 0 ? (
                  <EmptyState icon="billing" title="No bill to check yet">
                    This stay has no charges on its bill yet, so there is nothing to compare. The check runs again when charges are added.
                  </EmptyState>
                ) : (
                  <EmptyState icon="check" title="No billing gaps found">
                    Every service in the care record has a matching charge, and every charge has a supporting record.
                  </EmptyState>
                )}
              </Panel>
            ) : (
              groups.filter((g) => g.items.length).map((group) => (
                <Panel
                  key={group.kind}
                  className={`lk-group lk-tone-${GAP_TERMS[group.kind].tone}`}
                  title={GAP_TERMS[group.kind].title}
                  sub={GAP_TERMS[group.kind].meaning}
                  actions={<Pill tone={GAP_TERMS[group.kind].tone}>{group.items.length} {group.items.length === 1 ? "item" : "items"}</Pill>}
                  padded
                >
                  <p className="lk-next"><strong>What to do:</strong> {GAP_TERMS[group.kind].action}</p>
                  <div className="lk-findings">
                    {group.items.map((finding) => <FindingCard key={finding.id} finding={finding} all={findings} />)}
                  </div>
                </Panel>
              ))
            )}

            {data.unmapped_services?.length ? (
              <Panel title="Services that could not be checked" count={data.unmapped_services.length} padded>
                <p className="small muted">
                  These services are recorded, but they are not on the hospital price list, so this page cannot check their charges.
                  Some may be included in another charge, such as the room charge.
                </p>
                <ul className="lk-unmapped">
                  {data.unmapped_services.map((item, index) => (
                    <li key={`${item.label}-${index}`}>
                      {item.label} <span className="muted small">({item.kind.replaceAll("_", " ")})</span>{" "}
                      {item.evidence_event_ids.length ? <EvidenceChip eventIds={item.evidence_event_ids} /> : null}
                    </li>
                  ))}
                </ul>
              </Panel>
            ) : null}
          </>
        )}
      </div>

      <aside className="rail" aria-label="About this check">
        <Disclosure title="How this check works" defaultOpen>
          <div className="lk-help">
            <p>This page compares two things for the current stay:</p>
            <ul>
              <li><strong>The care record:</strong> procedures, IV antibiotics that were given, approved test requests, specialist consultations with a reply, and the number of whole days in a bed.</li>
              <li><strong>The bill:</strong> every charge on the patient's account.</li>
            </ul>
            <p>Each service is matched to a charge by its billing code (not by its name) and priced from the hospital price list. Services that are not on the price list are listed separately.</p>
            <p>Nothing is charged or changed automatically. A person must review every item.</p>
          </div>
        </Disclosure>
        <Disclosure title="Why totals can differ from Claim review">
          <p className="lk-help">
            Claim review compares each charge with the expected amount written on the bill and finds missing services by their name.
            This page uses billing codes and the hospital price list. Because the rules are different, the two totals can differ.
          </p>
        </Disclosure>
        {draft ? <DraftReview draft={draft} /> : (
          <Panel>
            <EmptyState icon="spark" title="No review summary yet">
              Write review summary creates a short draft from the findings on this page. A doctor checks and signs it.
            </EmptyState>
          </Panel>
        )}
      </aside>
    </div>
  );
}
