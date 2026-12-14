import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { get } from "../api";
import { PageHeader } from "../components/PageHeader";
import { Disclosure } from "../components/ui";
import { AlertQualityTable } from "../features/f14/AlertQualityTable";
import { KINDS, RecordDrawer } from "../features/insights/RecordDrawer";
import { Basis, FilterBar, SectionState } from "../features/insights/parts";
import { formatValue, query, useInsightParams } from "../features/insights/state";
import { formatHospitalDate } from "../dates";
import type { Performance } from "../features/insights/types";

/** MediBytes Performance: how often MediBytes output is approved, corrected or dismissed. Never called "accuracy". */
export function PerformancePage() {
  const p = useInsightParams(true);
  const queryClient = useQueryClient();
  const filters = { period: p.period, ward: p.ward, visit: p.visit };
  const perf = useQuery<Performance>({ queryKey: ["insights-performance", filters], queryFn: () => get(`/insights/performance${query(filters)}`) });
  const data = perf.data;

  /** Every number opens the records behind it. */
  const n = (value: number | null, kind: string, label: string, rule?: string): ReactNode =>
    value === null ? "—" : (
      <button type="button" className="ins-num" onClick={() => p.open(kind, rule ? { rule } : {})} aria-label={`${label}: ${value}. Show the records.`}>
        {value.toLocaleString("en-IN")}
      </button>
    );

  const stat = (label: string, value: ReactNode, basis: "measured" | "derived", note?: ReactNode) => (
    <div className="ins-stat">
      <span className="ins-card-head"><span className="ins-tile-label">{label}</span><Basis basis={basis} /></span>
      <span className="ins-tile-value">{value}</span>
      {note ? <span className="ins-tile-note">{note}</span> : null}
    </div>
  );

  return (
    <div className="page ins-page">
      <PageHeader title="MediBytes Performance" description="How MediBytes output is used: notes approved or corrected, report values confirmed or corrected, and how useful safety alerts are. Approval and correction rates, not accuracy." />
      <FilterBar wards={data?.filters.wards} visits={data?.filters.visits} asOfTime={data?.as_of} refreshing={perf.isFetching} allTime window={data?.window}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-performance"] })} />

      <section className="his-box ins-section">
        <h2 className="his-box-title">Notes</h2>
        <SectionState loading={perf.isLoading} error={perf.error} onRetry={() => void perf.refetch()}>
          {data ? (
            <>
              <div className="ins-cards">
                {stat("Generated", n(data.notes.generated, "drafts_generated", "Notes generated"), "measured", `${data.notes.pending} still waiting for sign-off`)}
                {stat("Approved unchanged", n(data.notes.approved_unchanged, "drafts_approved_unchanged", "Approved unchanged"), "measured")}
                {stat("Edited before sign-off", n(data.notes.edited, "drafts_edited", "Edited"), "measured")}
                {stat("Rejected", n(data.notes.rejected, "drafts_rejected", "Rejected"), "measured")}
                {stat("Approval rate (unchanged)", formatValue(data.notes.approval_rate, "%"), "derived", "approved unchanged ÷ approved or rejected")}
                {stat("Correction rate", formatValue(data.notes.correction_rate, "%"), "derived", "edited ÷ generated")}
              </div>
              {data.notes.by_feature.length ? (
                <table className="table">
                  <caption className="sr-only">Notes by type</caption>
                  <thead><tr><th>Note type</th><th className="right">Generated</th><th className="right">Approved unchanged</th><th className="right">Edited</th><th className="right">Rejected</th></tr></thead>
                  <tbody>
                    {data.notes.by_feature.map((row) => (
                      <tr key={row.feature}>
                        <td>{row.label}</td>
                        <td className="right">{row.generated}</td>
                        <td className="right">{row.approved_unchanged}</td>
                        <td className="right">{row.edited}</td>
                        <td className="right">{row.rejected}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <p className="his-box-empty">No notes generated in this period.</p>}
            </>
          ) : null}
        </SectionState>
      </section>

      <section className="his-box ins-section">
        <h2 className="his-box-title">Documents</h2>
        <SectionState loading={perf.isLoading} error={perf.error} onRetry={() => void perf.refetch()}>
          {data ? (
            <div className="ins-cards">
              {stat("Reports read", n(data.documents.read, "reports_received", "Reports read"), "measured")}
              {stat("Values confirmed", n(data.documents.values_confirmed, "values_confirmed", "Values confirmed"), "measured")}
              {stat("Values corrected", n(data.documents.values_corrected, "values_corrected", "Values corrected"), "measured",
                data.documents.corrections_counted_from ? `Counted from ${formatHospitalDate(data.documents.corrections_counted_from)}` : data.documents.corrections_reason)}
              {stat("Values typed by hand", n(data.documents.values_typed, "values_typed", "Values typed"), "measured", "read from the original by a person")}
            </div>
          ) : null}
        </SectionState>
      </section>

      <section className="his-box ins-section">
        <h2 className="his-box-title">Safety</h2>
        <SectionState loading={perf.isLoading} error={perf.error} onRetry={() => void perf.refetch()}>
          {data ? (
            <>
              <div className="ins-cards">
                {stat("Allergy conflicts found", n(data.safety.contradictions, "contradictions", "Allergy conflicts"), "measured",
                  data.safety.contradiction_rules.map((r) => `${r.rule_id}: ${r.label}`).join(" · "))}
              </div>
              <table className="table">
                <caption className="sr-only">Alerts raised in this period, by rule</caption>
                <thead><tr><th>Rule</th><th className="right">Raised</th><th className="right">Dismissed</th><th className="right">False positive</th><th className="right">False-positive rate <Basis basis="derived" /></th></tr></thead>
                <tbody>
                  {data.safety.rules.map((r) => (
                    <tr key={r.rule_id}>
                      <td><span className="mono">{r.rule_id}</span> {r.label}</td>
                      <td className="right">{n(r.raised, "alerts_raised", `${r.rule_id} raised`, r.rule_id)}</td>
                      <td className="right">{n(r.dismissed, "alerts_dismissed", `${r.rule_id} dismissed`, r.rule_id)}</td>
                      <td className="right">{n(r.false_positive, "alerts_false_positive", `${r.rule_id} false positive`, r.rule_id)}</td>
                      <td className="right">{formatValue(r.false_positive_rate, "%")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="ins-foot">False-positive rate: dismissals marked false positive ÷ dismissals given a reason category, for alerts raised in this period.</p>
            </>
          ) : null}
        </SectionState>
        <Disclosure title="Alert quality, all time (every patient)">
          <AlertQualityTable />
        </Disclosure>
      </section>

      {p.panel && KINDS[p.panel] ? (
        <RecordDrawer kind={p.panel} period={p.period} ward={p.ward} visit={p.visit} rule={p.rule || undefined}
          wards={data?.filters.wards} onClose={p.close} />
      ) : null}
    </div>
  );
}
