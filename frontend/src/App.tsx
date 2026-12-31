import { useEffect, useState } from "react";
import { Route, Routes } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { SIGNED_OUT_EVENT, session, signedInUser } from "./api";
import { DEMO_MODE } from "./demo/config";
import { SignIn, UnknownRole } from "./components/SignIn";
import { currentRole } from "./components/roles";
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
import { NotFoundPage } from "./pages/NotFound";

export default function App() {
  // The server answers only a signed-in user: ask its session who that is before anything loads.
  // The offline preview build answers from fixtures and has no sign-in.
  const queryClient = useQueryClient();
  const [auth, setAuth] = useState<"checking" | "signed-in" | "signed-out">(DEMO_MODE ? "signed-in" : "checking");
  useEffect(() => {
    if (DEMO_MODE) return;
    // Signed out (e.g. the session expired): the next person to sign in must not inherit the open patient.
    signedInUser().then(() => setAuth("signed-in"), () => { session.setPatient(null); setAuth("signed-out"); });
    // Drop everything read as the last user, so the next one never sees it.
    const onSignedOut = () => { queryClient.clear(); setAuth("signed-out"); };
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, [queryClient]);
  if (auth === "checking") return null;
  if (auth === "signed-out") return <SignIn onSignedIn={() => setAuth("signed-in")} />;
  // A role the app has no screens for gets no pages at all, never a default role's.
  const role = currentRole();
  if (!role) return <UnknownRole />;
  return (
    <Routes>
      <Route element={<Shell initialRole={role} />}>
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
      </Route>
      {/* Any other URL: the 404 page, outside the shell (signed-in users only: sign-in is shown above first). */}
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
