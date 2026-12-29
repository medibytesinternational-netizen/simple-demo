import { useCallback, useEffect, useState } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, demoSignIn, get, localDemoRoles, post, session, signOut } from "../api";
import { useCan } from "../session";
import type { AppState, Credits, Meta } from "../types";
import { EvidenceDrawer } from "./Evidence";
import { Modal } from "./Modal";
import { AccountDialog, ReauthPrompt, SecurityNotices } from "./AccountSecurity";
import { Launchpad } from "./Launchpad";
import { NoPatientSelected, NotForRole, PatientBar, Sidebar, TopBar } from "./Chrome";
import { Toaster } from "./Toaster";
import { ShortcutHelp, useShortcuts } from "./shortcuts";
import { rememberPatient } from "./recents";
import { RECENTS_QUERY_KEY } from "./useRecents";
import { Tour, tourSeen } from "./Tour";
import { ALL_ITEMS, findActive, isPatientRoute } from "./modules";
import { ROLES, STAFF, canSee, previewStaff, type AppRole } from "./roles";
import { DEMO_MODE, PREVIEW_LABEL } from "../demo/config";
import { NotFoundPage } from "../pages/NotFound";

// This file stays ASCII-only: a backend test reads it with the platform default encoding.
const SEP = String.fromCharCode(183);
const COLLAPSE_KEY = "mb.nav.collapsed";

// Documents still waiting for a person to confirm what OCR read.
const AWAITING_REVIEW = new Set(["needs_confirmation", "pending", "needs_manual_entry"]);

// Offline preview: a browser that last ran with an older staff list may hold a preview id that no longer
// exists; drop it once at load. A stale patient id is handled below: the server refuses it and the shell
// falls back. Outside the preview the signed-in user comes from the server's session (App.tsx).
const storedUser = session.user();
if (DEMO_MODE && storedUser && !STAFF.some((s) => s.id === storedUser)) session.setUser(null);

function readCollapsed() {
  try { return window.localStorage.getItem(COLLAPSE_KEY) === "1"; } catch { return false; }
}
const isNarrow = () => window.matchMedia("(max-width: 900px)").matches;

/** The app frame. App renders it only for a signed-in user whose role it knows (`initialRole`). */
export function Shell({ initialRole }: { initialRole: AppRole }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const tab = new URLSearchParams(location.search).get("tab");
  const [resetOpen, setResetOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [tourOpen, setTourOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [role, setRole] = useState<AppRole>(initialRole);
  const canReset = useCan("reset_workspace");
  // Only the server can say yes (local development); otherwise null and nothing about it shows.
  const demoRoles = useQuery({ queryKey: ["local-demo-roles"], queryFn: localDemoRoles, staleTime: Infinity, enabled: !DEMO_MODE }).data;

  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta"), refetchInterval: 30000 });
  const patientId = meta.data?.patient?.id;
  const state = useQuery<AppState>({
    queryKey: ["state", patientId],
    queryFn: () => get<AppState>(`/patients/${patientId}/state`),
    enabled: !!patientId,
  });
  // Credits are not in the preview fixtures; the preview does not ask for them.
  const credits = useQuery<Credits>({ queryKey: ["credits"], queryFn: () => get<Credits>("/credits"), refetchInterval: 15000, enabled: !DEMO_MODE });

  // A patient the server refuses (a stale or removed id) is forgotten instead of leaving every page in error:
  // the demo then opens its default patient, and clinical mode shows "No patient selected" (AZ-12).
  useEffect(() => {
    if (meta.error instanceof ApiError && meta.error.status === 403 && session.patient()) {
      session.setPatient(null);
      queryClient.invalidateQueries();
    }
  }, [meta.error, queryClient]);

  // Ctrl+K / Cmd+K opens search from anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // UX-09/10: G-key navigation, J/K rows, "/" to the table filter, "?" for the list. Keys never act on a clinical record.
  const go = useCallback((to: string) => navigate(to), [navigate]);
  const openHelp = useCallback(() => setHelpOpen(true), []);
  useShortcuts({ role, go, openHelp });

  // UX-11: a quick action opens an existing page and focuses its existing form (best effort, for about 3 seconds).
  useEffect(() => {
    const target = (location.state as { quick?: string } | null)?.quick;
    if (!target) return;
    let tries = 0;
    const timer = window.setInterval(() => {
      const el = document.querySelector<HTMLElement>(`[data-quick="${target}"]`);
      if (el) { el.scrollIntoView({ block: "center" }); el.focus(); window.clearInterval(timer); }
      else if (++tries > 15) window.clearInterval(timer);
    }, 200);
    return () => window.clearInterval(timer);
  }, [location.key]); // eslint-disable-line react-hooks/exhaustive-deps

  // A page change closes the phone navigation drawer.
  useEffect(() => setNavOpen(false), [location.pathname, location.search]);

  const reset = useMutation({
    mutationFn: (mode: string) => post(`/demo/reset?mode=${mode}`),
    onSuccess: () => {
      queryClient.clear();
      setResetOpen(false);
      navigate(ROLES[role].home);
    },
  });

  const active = findActive(location.pathname, tab);
  useEffect(() => {
    document.title = `${active?.label || "MediBytes"} ${SEP} MediBytes HMS`;
  }, [active?.label, location.pathname, location.search]);

  const openAlerts = state.data?.alerts.filter((alert) => alert.status === "open").length || 0;
  const overdue = state.data?.tasks.filter((t) => t.is_overdue && !["completed", "cancelled"].includes(t.status)).length || 0;
  const documents = state.data?.documents.filter((d) => AWAITING_REVIEW.has(d.ocr_status)).length || 0;
  const labs = state.data?.unreviewed_labs.length || 0;
  const counts = { alerts: openAlerts, overdue, documents, labs };
  // Status chip beside the patient's name: only what is already known (open alerts, a discharged stay); never "stable".
  const openCritical = state.data?.alerts.filter((a) => a.status === "open" && a.severity === "critical").length || 0;
  const patientStatus = meta.data?.encounter?.status === "discharged" ? { tone: "neutral" as const, text: "Discharged" }
    : openCritical ? { tone: "critical" as const, text: "Critical" }
    : openAlerts ? { tone: "warning" as const, text: "Alert" } : undefined;
  // Admin's Billing without a chosen patient is the hospital overview: no patient bar.
  const billingOverview = role === "admin" && location.pathname === "/revenue" && !new URLSearchParams(location.search).get("patient");
  const inPatient = isPatientRoute(location.pathname) && !billingOverview;
  // Clinical mode with no patient open: /meta names none, and a patient page asks for one (AZ-12).
  const noPatient = inPatient && !!meta.data && !meta.data.patient;
  // UX-01: the patient on screen (as the server's /meta names it) goes to the top of this person's recent list.
  // The server keeps the list per signed-in person and refuses a patient they may not open; the offline preview
  // has no server and keeps it in this tab.
  useEffect(() => {
    if (!inPatient || !patientId) return;
    if (DEMO_MODE) rememberPatient(patientId);
    else void post(`/recent-patients/${encodeURIComponent(patientId)}`).then(() => queryClient.invalidateQueries({ queryKey: RECENTS_QUERY_KEY }), () => undefined);
  }, [inPatient, patientId, queryClient]);
  // A known page with a ?tab= it does not have is a 404, never the page's default tab (fail closed). A real page or
  // tab this role may not open is not a 404: it gets the "Not available" panel below.
  const unknownTab = !active && ALL_ITEMS.some((item) => item.to.split("?")[0] === location.pathname);
  const allowed = !active || canSee(role, active.id);
  const me = DEMO_MODE ? previewStaff(session.user()) : session.signedIn();
  const userId = me?.id ?? "";
  const userName = me?.name ?? "";
  // UX-33: the tour opens once for a user who has not seen it; it can be skipped and replayed from Workspace settings.
  useEffect(() => { if (userId && !tourSeen(userId)) setTourOpen(true); }, [userId]);

  const toggleNav = () => {
    if (isNarrow()) { setNavOpen((v) => !v); return; }
    setCollapsed((v) => {
      try { window.localStorage.setItem(COLLAPSE_KEY, v ? "0" : "1"); } catch { /* storage blocked */ }
      return !v;
    });
  };

  if (unknownTab) return <NotFoundPage />;

  return (
    <div className="app hx-app">
      <a className="skip-link" href="#main-content">Skip to content</a>

      <TopBar
        role={role}
        userId={userId}
        userName={userName}
        counts={counts}
        preview={DEMO_MODE ? PREVIEW_LABEL : undefined}
        demoRoles={demoRoles}
        onMenu={toggleNav}
        onSearch={() => setSearchOpen(true)}
        onControls={() => setResetOpen(true)}
        onSwitchUser={(id) => {
          const next = previewStaff(id);
          session.setUser(next.id);  // offline preview only: there is no server session to change
          setRole(next.app);
          queryClient.clear();
          navigate(ROLES[next.app].home);
        }}
        onSwitchDemoRole={(key) => {
          // A fresh page load is the cleanest way to forget everything read as the last role.
          void demoSignIn(key).then(() => { queryClient.clear(); window.location.assign("/"); }, () => { window.location.assign("/"); });
        }}
        onSignOut={() => { void signOut().then(() => navigate("/")); }}
        onAccount={DEMO_MODE ? undefined : () => setAccountOpen(true)}
      />

      <div className={`hx-body${collapsed ? " nav-collapsed" : ""}`}>
        <Sidebar
          role={role}
          counts={counts}
          patientName={meta.data?.patient?.name}
          patientPlace={[meta.data?.encounter?.ward, meta.data?.encounter?.bed].filter(Boolean).join(" / ")}
          inPatient={inPatient}
          open={navOpen}
          collapsed={collapsed}
          onClose={() => setNavOpen(false)}
          onToggleCollapsed={toggleNav}
        />

        <div className="app-main">
          {inPatient && meta.data?.patient ? (
            <PatientBar crumb={{ listTo: canSee(role, "patients") ? "/patients" : undefined, page: active && active.to !== "/patient" ? active.label : undefined }} patient={{
              name: meta.data.patient.name,
              mrn: meta.data.patient.mrn,
              age: meta.data.patient.age,
              sex: meta.data.patient.sex,
              place: [meta.data.encounter?.ward, meta.data.encounter?.bed].filter(Boolean).join(" / "),
              allergies: meta.data.patient.allergies || [],
              status: patientStatus,
            }} />
          ) : null}

          <main className="content-scroll" id="main-content" tabIndex={-1}>
            <div className="content">
              {DEMO_MODE ? null : <SecurityNotices />}
              {!allowed ? <NotForRole role={role} page={active!.label} />
                : noPatient ? <NoPatientSelected page={active?.label || "This page"} listTo={canSee(role, "patients") ? "/patients" : undefined} />
                : <Outlet />}
            </div>
          </main>
        </div>
      </div>

      <Toaster />
      {tourOpen && userId ? <Tour role={role} userId={userId} onClose={() => setTourOpen(false)} /> : null}
      {helpOpen ? <ShortcutHelp role={role} onClose={() => setHelpOpen(false)} /> : null}
      {searchOpen ? <Launchpad role={role} counts={counts} onClose={() => setSearchOpen(false)} /> : null}
      <EvidenceDrawer />

      {DEMO_MODE ? null : <ReauthPrompt />}
      {accountOpen ? <AccountDialog onClose={() => setAccountOpen(false)} /> : null}
      {resetOpen ? (
        <Modal
          title="Workspace"
          onClose={() => setResetOpen(false)}
          footer={<button className="btn" onClick={() => setResetOpen(false)}>Close</button>}
        >
          <p className="fs-13 muted" style={{ marginTop: 0 }}>
            {DEMO_MODE
              ? "Workspace reset is not available in the preview environment. Refresh the page to clear anything added in this tab."
              : canReset
                ? "Reset the patient workspace. All reports, tasks, alerts, documents and audit entries are replaced."
                : "Only the Admin can reset the patient workspace."}
          </p>
          {!DEMO_MODE ? (
            <p className="small muted" style={{ marginTop: 0 }}>
              Analysis mode: {meta.data?.llm_mode === "live" ? "MediBytes Analysis" : "saved reports"}.
              {credits.data ? ` ${credits.data.balance.toLocaleString()} of ${credits.data.pack_size.toLocaleString()} credits remaining.` : ""}
            </p>
          ) : null}
          {canReset ? <p className="small mt-3 mb-0"><span className="demo-only">Demo only</span> Resetting replaces the demo patient's records. It is not a clinical action.</p> : null}
          {canReset ? <div className="grid-2 mt-3">
            <button className="choice-card" onClick={() => reset.mutate("start")} disabled={reset.isPending || DEMO_MODE}>
              <span className="card-title">Fresh start</span>
              <span className="small muted mt-1">Demographics and allergy only. Empty timeline.</span>
            </button>
            <button className="choice-card" onClick={() => reset.mutate("rehearsal")} disabled={reset.isPending || DEMO_MODE}>
              <span className="card-title">Rehearsal data</span>
              <span className="small muted mt-1">Existing admission, labs, medicines, tasks, alerts, bill and outside scan.</span>
            </button>
          </div> : null}
          <div className="button-row mt-3">
            <button className="btn" onClick={() => { setResetOpen(false); setTourOpen(true); }}>Take the tour</button>
            <button className="btn" onClick={() => {
              if (document.fullscreenElement) void document.exitFullscreen();
              else void document.documentElement.requestFullscreen?.();
            }}>Toggle full screen</button>
          </div>
          {reset.isPending ? <div className="banner mt-3" role="status"><span className="spinner" /> Resetting the patient workspace...</div> : null}
          {reset.isError ? <div className="error-box mt-3" role="alert">The patient workspace was not reset: {(reset.error as Error).message}</div> : null}
        </Modal>
      ) : null}
    </div>
  );
}
