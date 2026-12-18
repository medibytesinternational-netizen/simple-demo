// Who can see what. One place to edit role access: the sidebar, the Ctrl+K search and the
// page guard in the shell all read from here. The server still enforces every action.
import { session } from "../api";
import { DEMO_MODE } from "../demo/config";

export type AppRole = "admin" | "senior" | "junior" | "nurse";

/**
 * The starter staff: the offline preview's role menu and the task-assignment labels. Not who is signed
 * in: that comes from the server's session (currentRole). `role` is the server's role id; `app` the UI's.
 */
export const STAFF = [
  { id: "u_meera", name: "Dr. Meera Shah", role: "doctor", app: "admin" as AppRole, label: "Admin" },
  { id: "u_arjun", name: "Dr. Arjun Rao", role: "senior_doctor", app: "senior" as AppRole, label: "Senior doctor" },
  { id: "u_kiran", name: "Dr. Kiran Patel", role: "junior_doctor", app: "junior" as AppRole, label: "Junior doctor" },
  { id: "u_anita", name: "Nurse Anita Rao", role: "nurse", app: "nurse" as AppRole, label: "Nurse" },
];

type RoleConfig = {
  label: string;
  /** Page the role lands on after sign-in or role switch. */
  home: string;
  /** Nav item ids (see modules.ts) this role sees. */
  pages: string[];
};

// Page access per role. The server enforces every action; a page here may still be read-only.
// Admin runs the hospital (dashboard, registration, audit, billing) and keeps read-only patient pages
// for the dashboard's drill-downs. Senior, Junior and Nurse lists follow the agreed permission table.
export const ROLES: Record<AppRole, RoleConfig> = {
  admin: {
    label: "Admin",
    home: "/dashboard",
    pages: [
      "dashboard", "new-patient", "patients", "audit",
      "activity", "staff", "performance", "credits", "billing",
      // Draft pages, read-only, reached only through "Open to review" in the Admin's record drawers.
      "consult", "admission", "round", "progress", "icu", "referral", "meds", "requisition",
      "overview-patient", "timeline", "alerts", "tasks", "discharge", "followup", "claim", "leakage",
    ],
  },
  senior: {
    label: "Senior doctor",
    home: "/dashboard",
    pages: [
      "dashboard", "patients", "overview-patient", "timeline", "patient-progress",
      "consult", "admission", "round", "progress", "icu", "referral", "discharge",
      "alerts", "meds", "labs", "inbound", "requisition", "followup", "tasks",
    ],
  },
  junior: {
    label: "Junior doctor",
    home: "/dashboard",
    pages: [
      "dashboard", "patients", "overview-patient", "timeline", "patient-progress",
      "consult", "admission", "round", "progress", "icu", "referral", "discharge",
      "alerts", "meds", "labs", "inbound", "requisition", "tasks",
    ],
  },
  nurse: {
    label: "Nurse",
    home: "/dashboard",
    pages: ["dashboard", "patients", "overview-patient", "timeline", "patient-progress", "round", "progress", "icu", "discharge", "alerts", "meds", "labs", "inbound", "tasks"],
  },
};

// The server's role ids and the UI role each one uses. Any other role id has no screens here.
const APP_ROLES: Record<string, AppRole> = { doctor: "admin", senior_doctor: "senior", junior_doctor: "junior", nurse: "nurse" };

/** The UI role for a server role id, or null for one this app has no screens for (never a default). */
export function appRoleFor(serverRole: string | null | undefined): AppRole | null {
  return (serverRole && Object.hasOwn(APP_ROLES, serverRole) && APP_ROLES[serverRole]) || null;
}

/** Offline preview only: the staff member picked in its role menu, the first until one is picked. */
export function previewStaff(id: string | null | undefined) {
  return STAFF.find((s) => s.id === id) || STAFF[0];
}

/**
 * The signed-in user's UI role, from the server's session: null when no one is signed in or the role is
 * unknown. The offline preview has no server, so there it is the role picked in the preview's menu.
 */
export function currentRole(): AppRole | null {
  if (DEMO_MODE) return previewStaff(session.user()).app;
  return appRoleFor(session.signedIn()?.role);
}

export function canSee(role: AppRole, itemId: string): boolean {
  return ROLES[role].pages.includes(itemId);
}
