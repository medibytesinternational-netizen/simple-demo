import { useNavigate } from "react-router-dom";
import { useOpenChart } from "./openChart";
import { usePatientDirectory } from "./patientDirectory";
import { useRecentIds } from "./useRecents";
import { session } from "../api";
import { usePatientId } from "../session";

/** UX-01: the patients opened earlier in this browser session. IDs only; ward, bed and status come from the existing directory, which already respects who may see which patient. */
export function RecentPatients({ current }: { current?: string }) {
  const ids = useRecentIds();
  const directory = usePatientDirectory();
  const openChart = useOpenChart();
  const navigate = useNavigate();
  const open = usePatientId(); // the open patient even when none was picked by hand yet (fresh sign-in)
  const rows = ids.filter((id) => id !== (current ?? (open || session.patient()))).map((id) => directory.rows.find((r) => r.id === id)).filter((r) => !!r);
  if (!rows.length) return null;
  return (
    <div className="hx-recents" role="group" aria-label="Recent patients">
      <div className="hx-nav-title">Recent patients</div>
      <ul>
        {rows.map((r) => r && (
          <li key={r.id}>
            <button type="button" className="hx-recent" onClick={() => (r.chartAvailable ? openChart(r.id) : navigate(`/patients?patient=${encodeURIComponent(r.id)}`))}>
              <span className="hx-recent-name">{r.name}</span>
              <span className="hx-recent-sub">{[r.ward, r.bed].filter(Boolean).join(" / ") || r.mrn}{r.criticalAlerts ? " · Critical" : r.status === "discharged" ? " · Discharged" : r.openAlerts ? " · Alert" : ""}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
