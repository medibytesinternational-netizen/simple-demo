import { useQuery } from "@tanstack/react-query";
import { get } from "./api";
import type { Meta } from "./types";

/** True when the acting user may do `action` (the server enforces this too). With one role this is
 * true for every action the doctor holds; only `ingest` (the hospital system link's) is false. */
export function useCan(action: string): boolean {
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta"), refetchInterval: 30000 });
  return !!meta.data?.allowed_actions?.includes(action);
}

/** The acting user's role. Always "doctor" while there is one staff role; no page branches on it. */
export function useRole(): string {
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta"), refetchInterval: 30000 });
  return meta.data?.user?.role ?? "";
}

/** The patient currently open, or "" when none is selected (clinical mode, AZ-12). */
export function usePatientId(): string {
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta"), refetchInterval: 30000 });
  return meta.data?.patient?.id ?? "";
}

/**
 * Who holds an action, in words, for the line that explains a missing button (UX-29). It repeats the permission table
 * in services/identity.py PERMISSIONS, and a backend test fails if the two drift. It never decides anything: a button
 * is hidden or disabled from `useCan` (the server's own answer), and the server still refuses the rest.
 */
export const ACTION_HOLDERS: Record<string, string> = {
  approve_draft: "senior doctor",
  reject_draft: "senior doctor",
  sign_discharge: "senior doctor",
  acknowledge_critical_alert: "senior doctor",
  dismiss_alert: "senior doctor",
  review_lab: "doctor",
  acknowledge_alert: "clinical staff member (senior doctor, junior doctor or nurse)",
  give_medicine: "nurse",
};

/** "Only a senior doctor can acknowledge a critical alert." for ("acknowledge_critical_alert", "acknowledge a critical alert"). */
export const onlyHolderCan = (action: string, what: string) => `Only a ${ACTION_HOLDERS[action]} can ${what}.`;
