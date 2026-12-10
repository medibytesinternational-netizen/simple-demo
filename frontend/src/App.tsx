import { lazy, Suspense } from "react";
import { Outlet, Route, Routes, useLocation } from "react-router-dom";
import { Shell } from "./components/Shell";
import { PageErrorBoundary } from "./components/PageErrorBoundary";
import { RoleHome } from "./components/Chrome";

// Each page loads on first visit, keeping the main bundle small.
const TimelinePage = lazy(() => import("./pages/Timeline").then((m) => ({ default: m.TimelinePage })));
const NotesPage = lazy(() => import("./pages/Notes").then((m) => ({ default: m.NotesPage })));
const SafetyPage = lazy(() => import("./pages/Safety").then((m) => ({ default: m.SafetyPage })));
const TasksPage = lazy(() => import("./pages/Tasks").then((m) => ({ default: m.TasksPage })));
const DocumentsPage = lazy(() => import("./pages/Documents").then((m) => ({ default: m.DocumentsPage })));
const DischargePage = lazy(() => import("./pages/Discharge").then((m) => ({ default: m.DischargePage })));
const RevenuePage = lazy(() => import("./pages/Revenue").then((m) => ({ default: m.RevenuePage })));
const DashboardPage = lazy(() => import("./pages/Dashboard").then((m) => ({ default: m.DashboardPage })));
const PatientsPage = lazy(() => import("./pages/Patients").then((m) => ({ default: m.PatientsPage })));
const AuditPage = lazy(() => import("./pages/Audit").then((m) => ({ default: m.AuditPage })));
const PatientOverviewPage = lazy(() => import("./pages/PatientOverview").then((m) => ({ default: m.PatientOverviewPage })));
const ProgressPage = lazy(() => import("./pages/Progress").then((m) => ({ default: m.ProgressPage })));
const NewPatientPage = lazy(() => import("./pages/NewPatient").then((m) => ({ default: m.NewPatientPage })));

export default function App() {
  const location = useLocation();
  return (
    <Routes>
      <Route element={<Shell />}>
        {/* Keyed by path: a page that failed to load is forgotten when another page opens. */}
        <Route element={<PageErrorBoundary key={location.pathname}><Suspense fallback={<div className="page" role="status"><span className="spinner" /></div>}><Outlet /></Suspense></PageErrorBoundary>}>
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
          <Route path="*" element={<RoleHome />} />
        </Route>
      </Route>
    </Routes>
  );
}
