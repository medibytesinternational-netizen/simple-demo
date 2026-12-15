import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, get, session } from "../api";
import type { ClaimPrep, Draft, Leakage, Meta } from "../types";
import { useCan } from "../session";
import { ClaimReviewView } from "../features/f12/ClaimReviewView";
import { LeakageView } from "../features/f13/LeakageView";
import { PageHeader } from "../components/PageHeader";
import { Banner, Pill, Tabs } from "../components/ui";
import { RecordDrawer } from "../features/insights/RecordDrawer";
import { TrendChart } from "../features/insights/TrendChart";
import { FilterBar, SectionState, StatusTile } from "../features/insights/parts";
import { changeText, query, useInsightParams } from "../features/insights/state";
import type { ClaimCounts, Overview } from "../features/insights/types";

export function RevenuePage() {
  const [params] = useSearchParams();
  const admin = useCan("view_insights");
  // Admin: the bill shown is only ever the patient named in the address (?patient=). Without one, no patient's
  // bill loads (there is no fallback patient): the hospital overview shows instead.
  const patientId = admin ? params.get("patient") : null;
  if (admin && !patientId) return <BillingOverview />;
  return <PatientBilling patientId={patientId} admin={admin} />;
}

function BillingOverview() {
  return (
    <div className="pg-revenue">
      <PageHeader title="Billing" description="Claims across the hospital in the chosen period. To see one patient's bill, use Billing on their row in Patients." />
      <HospitalClaims />
      <Banner tone="info" role="status" actions={<Link className="btn btn-sm" to="/patients">Go to Patients</Link>}>
        No patient selected. Choose Billing on a patient's row to see that patient's claim review and revenue leakage.
      </Banner>
    </div>
  );
}

function PatientBilling({ patientId, admin }: { patientId: string | null; admin: boolean }) {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") || "claim";
  const queryClient = useQueryClient();
  const canWork = useCan("revenue_work");
  // Every request names the patient from the address, and the open patient follows it, so the patient bar,
  // this page and its actions are always about the same person.
  const scope = patientId ? { headers: { "X-Patient-Id": patientId } } : undefined;
  useEffect(() => {
    if (patientId && session.patient() !== patientId) {
      session.setPatient(patientId);
      void queryClient.invalidateQueries();
    }
  }, [patientId, queryClient]);
  const meta = useQuery<Meta>({ queryKey: ["meta", patientId], queryFn: () => get<Meta>("/meta", scope) });
  const patient = meta.data?.patient;

  const claim = useQuery<ClaimPrep>({ queryKey: ["claim-prep", patientId], queryFn: () => get("/revenue/claim-prep", scope) });
  const leakage = useQuery<Leakage>({
    queryKey: ["leakage", patientId],
    queryFn: () => get("/revenue/leakage", scope),
    enabled: tab === "leakage",
  });
  const drafts = useQuery<{ drafts: Draft[] }>({
    queryKey: ["drafts", tab === "claim" ? "F12" : "F13", patientId],
    queryFn: () => get(`/drafts?feature=${tab === "claim" ? "F12" : "F13"}&limit=1`, scope),
  });

  const prepare = useMutation({
    mutationFn: () => api<any>("/revenue/claim-prep/prepare", { method: "POST", ...scope }),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const explain = useMutation({
    mutationFn: () => api<any>(tab === "claim" ? "/revenue/claim-prep/explain" : "/revenue/leakage/explain", { method: "POST", ...scope }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const latest = drafts.data?.drafts?.[0];
  const tabItems = [
    { key: "claim", label: "Claim review" },
    { key: "leakage", label: "Revenue leakage" },
  ];
  return (
    <div className="pg-revenue">
      <PageHeader
        title={tab === "leakage" ? "Revenue leakage" : "Claim review"}
        description={tab === "leakage"
          ? "Checks this stay's bill against the care record and the hospital price list, and lists anything that may need correcting."
          : "Checks this stay's insurance claim for missing documents, billing problems and conflicting records before a person reviews it."}
        meta={<><Pill icon="info">Review only: nothing is submitted or charged</Pill> <Pill tone="warning">Demo bill data</Pill></>}
      />

      {admin && patient ? (
        <div className="button-row" style={{ alignItems: "center", marginTop: 16 }}>
          <h2 className="his-box-title" style={{ margin: 0 }}>Billing for {patient.name} ({patient.mrn})</h2>
          <Link className="btn btn-sm" to="/revenue">Hospital billing</Link>
        </div>
      ) : null}
      <Tabs label="Revenue" items={tabItems} value={tab} onSelect={(key) => { prepare.reset(); explain.reset(); setParams((prev) => { const next = new URLSearchParams(prev); next.set("tab", key); return next; }); }} />

      {tab === "claim" ? (
        <ClaimReviewView
          data={claim.data}
          isLoading={claim.isLoading}
          isError={claim.isError}
          errorMessage={claim.error ? (claim.error as Error).message : undefined}
          onRetry={() => void claim.refetch()}
          canWork={canWork}
          preparing={prepare.isPending}
          prepared={prepare.isSuccess ? prepare.data?.review : null}
          prepareError={prepare.isError ? (prepare.error as Error).message : null}
          onPrepare={() => { explain.reset(); prepare.mutate(); }}
          explaining={explain.isPending}
          explained={explain.isSuccess}
          explainError={explain.isError ? (explain.error as Error).message : null}
          onExplain={() => { prepare.reset(); explain.mutate(); }}
          draft={latest}
        />
      ) : (
        <LeakageView
          data={leakage.data}
          isLoading={leakage.isLoading}
          isError={leakage.isError}
          errorMessage={leakage.error ? (leakage.error as Error).message : undefined}
          onRetry={() => void leakage.refetch()}
          billLineCount={claim.data?.billed_items.length}
          canWork={canWork}
          explaining={explain.isPending}
          explainError={explain.isError ? (explain.error as Error).message : null}
          onExplain={() => explain.mutate()}
          draft={latest}
        />
      )}
    </div>
  );
}

/** Admin: claims across all patients in the chosen period, and the hospital revenue-at-risk figure. */
function HospitalClaims() {
  const p = useInsightParams();
  const queryClient = useQueryClient();
  const claims = useQuery<ClaimCounts>({ queryKey: ["insights-claims", p.period], queryFn: () => get(`/insights/claims${query({ period: p.period })}`) });
  const overview = useQuery<Overview>({ queryKey: ["insights-overview"], queryFn: () => get("/insights/overview") });
  const data = claims.data;
  const risk = overview.data?.tiles.find((tile) => tile.key === "revenue_at_risk");
  return (
    <section className="his-box ins-section">
      <h2 className="his-box-title">Revenue and claims · all patients</h2>
      <FilterBar periodOnly asOfTime={data?.as_of} window={data?.window} refreshing={claims.isFetching}
        onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["insights-claims"] }).then(() => queryClient.invalidateQueries({ queryKey: ["insights-overview"] }))} />
      <SectionState loading={claims.isLoading} error={claims.error} onRetry={() => void claims.refetch()}>
        {data ? (
          <>
            <div className="ins-cards">
              <div className="ins-stat"><span className="ins-tile-label">Review packs prepared</span><span className="ins-tile-value">{data.claims}</span>
                <span className="ins-change">{changeText({ ...data, current: data.claims, unit: "" })}</span></div>
              <div className="ins-stat"><span className="ins-tile-label">Revenue lost to claim deductions</span><span className="ins-tile-value">No data</span>
                <span className="ins-tile-note">{data.deductions_reason}</span></div>
              {risk ? <StatusTile tile={risk} onOpen={() => p.open("revenue_at_risk")} /> : null}
            </div>
            <TrendChart window={data.window} metric={{
              key: "claims", label: "Review packs prepared", basis: "measured", unit: "", noun: "review packs", better: "",
              current: data.claims, previous: data.claims_previous, change: data.change, change_pct: data.change_pct,
              no_previous: data.no_previous, series: data.series,
            }} />
            <p className="ins-foot">Review packs prepared: claim review packs saved with Prepare review pack, by day. These are not submitted insurer claims: the app sends nothing to an insurer and stores no insurer replies.</p>
          </>
        ) : null}
      </SectionState>
      {p.panel === "revenue_at_risk" ? <RecordDrawer kind="revenue_at_risk" period={p.period} wards={overview.data?.filters.wards} onClose={p.close} demoBill /> : null}
    </section>
  );
}
