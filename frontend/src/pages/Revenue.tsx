import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { get, post } from "../api";
import type { ClaimPrep, Draft, Leakage } from "../types";
import { useCan } from "../session";
import { ClaimReviewView } from "../features/f12/ClaimReviewView";
import { LeakageView } from "../features/f13/LeakageView";
import { PageHeader } from "../components/PageHeader";
import { Pill, Tabs } from "../components/ui";

export function RevenuePage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") || "claim";
  const queryClient = useQueryClient();
  const canWork = useCan("revenue_work");

  const claim = useQuery<ClaimPrep>({ queryKey: ["claim-prep"], queryFn: () => get("/revenue/claim-prep") });
  const leakage = useQuery<Leakage>({
    queryKey: ["leakage"],
    queryFn: () => get("/revenue/leakage"),
    enabled: tab === "leakage",
  });
  const drafts = useQuery<{ drafts: Draft[] }>({
    queryKey: ["drafts", tab === "claim" ? "F12" : "F13"],
    queryFn: () => get(`/drafts?feature=${tab === "claim" ? "F12" : "F13"}&limit=1`),
  });

  const prepare = useMutation({
    mutationFn: () => post<any>("/revenue/claim-prep/prepare"),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const explain = useMutation({
    mutationFn: () => post<any>(tab === "claim" ? "/revenue/claim-prep/explain" : "/revenue/leakage/explain"),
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

      <Tabs label="Revenue" items={tabItems} value={tab} onSelect={(key) => { prepare.reset(); explain.reset(); setParams({ tab: key }); }} />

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
