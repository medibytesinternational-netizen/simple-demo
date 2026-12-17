import { useEffect, useState } from "react";
import { RECENTS_EVENT, recentPatientIds } from "./recents";

/** The recent patient IDs, kept in step across the sidebar and search. */
export function useRecentIds(): string[] {
  const [ids, setIds] = useState(recentPatientIds);
  useEffect(() => {
    const update = () => setIds(recentPatientIds());
    window.addEventListener(RECENTS_EVENT, update);
    return () => window.removeEventListener(RECENTS_EVENT, update);
  }, []);
  return ids;
}
