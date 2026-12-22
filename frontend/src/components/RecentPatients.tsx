import { useNavigate } from "react-router-dom";
import { useOpenChart } from "./openChart";
import { usePatientDirectory } from "./patientDirectory";
import { useRecentIds } from "./useRecents";
import { session } from "../api";

/** The signed-in person's recently opened patients, newest first, the open one included and marked. IDs come from the server
 * (useRecents.ts); ward, bed and status come from the existing directory, which already respects who may see which patient. */
// `showEmpty`: keep the heading with a short note when there is nothing yet (clinical roles); the Admin's block hides.
// `onOpen`: called after a click, so the phone sidebar closes like the other links.
export function RecentPatients({ showEmpty = false, onOpen }: { showEmpty?: boolean; onOpen?: () => void }) {
  const ids = useRecentIds();
  const directory = usePatientDirectory();
  const openChart = useOpenChart();
  const navigate = useNavigate();
  const open = session.patient(); // picked by hand: a fresh sign-in has none, so nothing is marked
  const rows = ids.map((id) => directory.rows.find((r) => r.id === id)).filter((r) => !!r);
  if (!rows.length && !showEmpty) return null;
  return (
    <div className="hx-recents" role="group" aria-label="Recent patients">
      <div className="hx-nav-title">Recent patients</div>
      {!rows.length ? <p className="hx-recent-sub hx-recent-empty">Patients you open appear here.</p> : null}
      <ul>
        {rows.map((r) => r && (
          <li key={r.id}>
            <button type="button" className={`hx-recent${r.id === open ? " current" : ""}`} aria-current={r.id === open ? "true" : undefined} onClick={() => { onOpen?.(); if (r.chartAvailable) openChart(r.id); else navigate(`/patients?patient=${encodeURIComponent(r.id)}`); }}>
              <span className="hx-recent-name">{r.name}</span>
              <span className="hx-recent-sub">{[r.ward, r.bed].filter(Boolean).join(" / ") || r.mrn}{r.criticalAlerts ? " · Critical" : r.status === "discharged" ? " · Discharged" : r.openAlerts ? " · Alert" : ""}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
