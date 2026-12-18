import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { get, post } from "../../api";
import { onlyHolderCan, useCan } from "../../session";
import { CharCounter, WhoNote } from "../../components/ux";
import { Banner, Field, Panel } from "../../components/ui";
import type { Draft, Meta } from "../../types";
import type { Readiness } from "./types";
import { MIN_REASON, reasonOk, warningCount } from "./types";

/** Approve (with a reason when there are open alerts or tasks) or reject a discharge summary draft. */
export function SignPanel({ draft, readiness }: { draft: Draft; readiness: Readiness | undefined }) {
  const queryClient = useQueryClient();
  const canApprove = useCan("sign_discharge");
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta") });
  const [reason, setReason] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [error, setError] = useState("");

  const needsReason = warningCount(readiness?.warnings) > 0;
  const blocked = !!readiness && !readiness.ready;

  const approve = useMutation({
    mutationFn: () =>
      // The server records the signer as the acting user and the time from its own clock.
      post<any>(`/drafts/${draft.id}/approve`, {
        ...(needsReason ? { override: { reason: reason.trim() } } : {}),
      }),
    onSuccess: () => {
      setError("");
      queryClient.invalidateQueries();
    },
    onError: (err: any) => setError(String(err?.message || err)),
  });

  const reject = useMutation({
    mutationFn: () => post<any>(`/drafts/${draft.id}/reject`, { reason: rejectReason.trim(), actor: meta.data?.user.name }),
    onSuccess: () => {
      setError("");
      setRejecting(false);
      setRejectReason("");
      queryClient.invalidateQueries();
    },
    onError: (err: any) => setError(String(err?.message || err)),
  });

  // Only the senior doctor signs the discharge; other roles see the summary without a Sign button.
  // UX-29: a role that cannot sign is told who does, instead of seeing nothing (only once the role is known).
  const closed = draft.status === "approved" || draft.status === "rejected";
  if (!canApprove || draft.status === "approved" || draft.status === "rejected") {
    return !canApprove && !closed && meta.data ? <WhoNote>{onlyHolderCan("sign_discharge", "sign this discharge summary")}</WhoNote> : null;
  }

  // UX-25: the same conditions that disable Approve, said in words.
  const whyDisabled = blocked
    ? "Approve is unavailable: required documentation is missing."
    : needsReason && !reasonOk(reason)
      ? `Approve is unavailable until the reason has at least ${MIN_REASON} characters.`
      : "";

  return (
    <Panel
      className="sign-panel"
      title="Approve discharge"
      sub="Nothing is written until you approve. Signing locks the encounter and escalates tasks that are still open."
      padded
    >
      <div className="flex-col gap-3">
        {blocked ? (
          <Banner tone="warning" role="status">
            Required documentation is missing. This summary cannot be approved yet.
          </Banner>
        ) : null}
        {needsReason && !blocked ? (
          <Field label="Why discharge with open alerts, open tasks or undecided medicine differences?" htmlFor="discharge-override-reason" required>
            <input
              id="discharge-override-reason"
              className="input"
              value={reason}
              aria-describedby="discharge-override-count"
              onChange={(event) => setReason(event.target.value)}
            />
            <CharCounter id="discharge-override-count" value={reason} min={MIN_REASON} />
          </Field>
        ) : null}
        {error ? <Banner tone="warning" role="alert">{error}</Banner> : null}
        <div className="button-row">
          <button
            className="btn btn-primary"
            disabled={!canApprove || blocked || approve.isPending || (needsReason && !reasonOk(reason))}
            onClick={() => approve.mutate()}
            aria-busy={approve.isPending || undefined}
          >
            {approve.isPending ? <><span className="spinner" /> Signing…</> : "Approve and discharge"}
          </button>
          <button className="btn btn-danger btn-sm" disabled={!canApprove} onClick={() => setRejecting(!rejecting)} aria-expanded={rejecting}>
            Reject
          </button>
        </div>
        {whyDisabled ? <p className="why-disabled" role="status">{whyDisabled}</p> : null}
        {rejecting ? (
          <div className="form-row">
            <Field label="Why reject this summary?" htmlFor="discharge-reject-reason">
              <input
                id="discharge-reject-reason"
                className="input"
                value={rejectReason}
                aria-describedby="discharge-reject-count"
                onChange={(event) => setRejectReason(event.target.value)}
              />
              <CharCounter id="discharge-reject-count" value={rejectReason} min={MIN_REASON} />
            </Field>
            <button
              className="btn btn-danger btn-sm"
              disabled={!reasonOk(rejectReason) || reject.isPending}
              onClick={() => reject.mutate()}
              aria-busy={reject.isPending || undefined}
            >
              {reject.isPending ? <span className="spinner" /> : null}
              Reject with reason
            </button>
          </div>
        ) : null}
      </div>
    </Panel>
  );
}
