import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { post } from "../../api";

/** A doctor rejects values read wrongly (AZ-04). They can then never be saved; the right values are typed instead. */
export function RejectValuesForm({ documentId, onError }: { documentId: string; onError: (message: string) => void }) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const reject = useMutation({
    mutationFn: () => post(`/documents/${documentId}/reject-values`, { reason: reason.trim() }),
    onSuccess: () => {
      onError("");
      setReason("");
      queryClient.invalidateQueries();
    },
    onError: (err: any) => onError(String(err?.message || err)),
  });
  return (
    <div className="manual-entry">
      <label className="field-name" htmlFor={`reject-${documentId}`}>Why are these values wrong?</label>
      <textarea
        id={`reject-${documentId}`}
        className="textarea small"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        placeholder="For example: the reader took the reference range as the result. The reason is audited."
      />
      <div className="button-row mt-2">
        <button className="btn btn-danger btn-sm" onClick={() => reject.mutate()} disabled={reason.trim().length < 10 || reject.isPending}>
          {reject.isPending ? "Rejecting..." : "Reject extracted values"}
        </button>
        <span className="small muted">The values leave the form and cannot be saved. Type the correct ones from the original.</span>
      </div>
    </div>
  );
}
