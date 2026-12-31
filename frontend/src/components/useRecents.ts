import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { get } from "../api";
import { DEMO_MODE } from "../demo/config";
import { RECENTS_EVENT, recentPatientIds } from "./recents";

export const RECENTS_QUERY_KEY = ["recent-patients"];

/**
 * The signed-in person's recently viewed patient IDs, newest first (the server keeps at most 20 and only this
 * person's). The sidebar and search show the first 5; the Patients page's Recent tab shows them all. The offline
 * preview has no server and keeps them in this tab (recents.ts).
 */
export function useRecentIds(limit = 5): string[] {
  const [local, setLocal] = useState(recentPatientIds);
  useEffect(() => {
    if (!DEMO_MODE) return;
    const update = () => setLocal(recentPatientIds());
    window.addEventListener(RECENTS_EVENT, update);
    return () => window.removeEventListener(RECENTS_EVENT, update);
  }, []);
  const server = useQuery<{ patients: { patient_id: string }[] }>({
    queryKey: RECENTS_QUERY_KEY, queryFn: () => get("/recent-patients"), enabled: !DEMO_MODE,
  });
  const ids = DEMO_MODE ? local : server.data?.patients.map((p) => p.patient_id) ?? [];
  return ids.slice(0, limit);
}
