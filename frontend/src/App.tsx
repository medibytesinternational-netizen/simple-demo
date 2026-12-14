import { Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { RoleHome } from "./components/Chrome";
import { TimelinePage } from "./pages/Timeline";
import { NotesPage } from "./pages/Notes";
import { SafetyPage } from "./pages/Safety";
import { TasksPage } from "./pages/Tasks";
import { DocumentsPage } from "./pages/Documents";
import { DischargePage } from "./pages/Discharge";
import { RevenuePage } from "./pages/Revenue";
import { DashboardPage } from "./pages/Dashboard";
import { PatientsPage } from "./pages/Patients";
import { AuditPage } from "./pages/Audit";
import { PatientOverviewPage } from "./pages/PatientOverview";
import { ProgressPage } from "./pages/Progress";
import { NewPatientPage } from "./pages/NewPatient";
import { HospitalActivityPage } from "./pages/HospitalActivity";
import { StaffPage } from "./pages/Staff";
import { PerformancePage } from "./pages/Performance";
import { CreditsPage } from "./pages/Credits";

export default function App() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<RoleHome />} />
        <Route path="/patient" element={<PatientOverviewPage />} />
        <Route path="/timeline" element={<TimelinePage />} />
        <Route path="/progress" element={<ProgressPage />} />
        <Route path="/notes" element={<NotesPage />} />
        <Route path="/safety" element={<SafetyPage />} />
        <Route path="/tasks" element={<TasksPage />} />
        <Route path="/documents" element={<DocumentsPage />} />
        <Route path="/discharge" element={<DischargePage />} />
        <Route path="/revenue" element={<RevenuePage />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/patients" element={<PatientsPage />} />
        <Route path="/patients/new" element={<NewPatientPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/activity" element={<HospitalActivityPage />} />
        <Route path="/staff" element={<StaffPage />} />
        <Route path="/performance" element={<PerformancePage />} />
        <Route path="/credits" element={<CreditsPage />} />
        <Route path="*" element={<RoleHome />} />
      </Route>
    </Routes>
  );
}
