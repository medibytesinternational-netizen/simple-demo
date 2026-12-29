import { Link, Navigate, useLocation } from "react-router-dom";
import { ADMIN_NAV, ALL_ITEMS, COUNT_TONE, NAV_GROUPS, type CountKey, type NavGroup } from "./modules";
import { ROLES, STAFF, canSee, currentRole, type AppRole } from "./roles";
import { Icon } from "./icons";
import { RecentPatients } from "./RecentPatients";
import { DEMO_MODE } from "../demo/config";
import type { DemoRole } from "../api";

// ASCII-only file (see Shell.tsx).
const SEP = String.fromCharCode(183);

/* ---------------------------------------------------------------- top bar */

export function TopBar({ role, userId, userName, counts, preview, demoRoles, onMenu, onSearch, onControls, onSwitchUser, onSwitchDemoRole, onSignOut, onAccount }: {
  role: AppRole;
  userId: string;
  userName: string;
  counts: Record<CountKey, number>;
  preview?: string;
  demoRoles?: DemoRole[] | null; // local development sign-in only: switch role without a password
  onMenu: () => void;
  onSearch: () => void;
  onControls: () => void;
  onSwitchUser: (id: string) => void;
  onSwitchDemoRole: (key: string) => void;
  onSignOut: () => void;
  onAccount?: () => void;
}) {
  const showAlerts = canSee(role, "alerts");
  return (
    <header className="hx-top">
      <button type="button" className="hx-icon-btn hx-menu-btn" onClick={onMenu} aria-label="Show or hide navigation">
        <Icon name="menu" size={18} />
      </button>
      <Link to={ROLES[role].home} className="hx-brand">MediBytes <span>HMS</span></Link>
      {preview ? <span className="hx-preview">{preview}</span> : null}

      <button type="button" className="hx-search" onClick={onSearch} aria-label="Search pages or patients (Ctrl+K)">
        <Icon name="search" size={15} />
        <span className="hx-search-text">Search pages or patients</span>
        <kbd>Ctrl K</kbd>
      </button>

      <div className="hx-top-right">
        {showAlerts ? (
          <Link to="/safety?tab=alerts" className="hx-alerts" aria-label={`${counts.alerts} open alerts`} title="Open alerts">
            <Icon name="alert" size={16} />
            <span className="hx-hide-sm">Alerts</span>
            {counts.alerts ? <b>{counts.alerts}</b> : null}
          </Link>
        ) : null}
        {DEMO_MODE ? (
          <label className="hx-role">
            <span className="hx-hide-sm">Role</span>
            <select value={userId} onChange={(e) => onSwitchUser(e.target.value)} aria-label="Preview as">
              {STAFF.map((s) => <option key={s.id} value={s.id}>{s.label} {SEP} {s.name}</option>)}
            </select>
          </label>
        ) : (
          <span className="hx-role">
            {demoRoles ? (<>
              <span className="demo-only" title="Local demo sign-in. Not part of the real product; it exists only on this computer.">Demo only</span>
              <select value={demoRoles.find((r) => r.user_id === userId)?.key ?? ""} onChange={(e) => onSwitchDemoRole(e.target.value)} aria-label="Switch demo role">
                {demoRoles.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}
              </select>
            </>) : null}
            <span className="hx-hide-sm">{ROLES[role].label} {SEP} {userName}</span>
            {onAccount ? <button type="button" className="hx-signout" onClick={onAccount}>Your sign-in</button> : null}
            <button type="button" className="hx-signout" onClick={onSignOut}>Sign out</button>
          </span>
        )}
        <button type="button" className="hx-icon-btn" onClick={onControls} aria-label="Workspace settings" title="Workspace settings">
          <Icon name="more" size={18} />
        </button>
      </div>
    </header>
  );
}

/* ---------------------------------------------------------- patient banner */

export type PatientInfo = { name: string; mrn: string; age?: number; sex?: string; place: string; allergies: string[]; status?: { tone: "critical" | "warning" | "neutral"; text: string } };

// A shape per tone as well as a colour (UX-19). Escapes keep this file ASCII-only (see Shell.tsx).
const STATUS_GLYPH = { critical: "\u25B2", warning: "\u25C6", neutral: "\u25CB" };

/** Fixed identity strip on every patient page: who this is, where they are, what they react to. */
export function PatientBar({ patient, crumb }: { patient: PatientInfo; crumb?: { listTo?: string; homeTo?: string; page?: string } }) {
  const CRUMB_SEP = "\u203A"; // UX-04: Patient list > patient > page
  return (
    <div className="hx-patient" aria-label="Open patient">
      {crumb ? (
        <nav className="hx-crumb" aria-label="Breadcrumb">
          {crumb.listTo ? <><Link to={crumb.listTo}>Patient list</Link><span aria-hidden="true"> {CRUMB_SEP} </span></> : null}
          {crumb.page ? <Link to={crumb.homeTo || "/patient"}>{patient.name}</Link> : <span aria-current="page">{patient.name}</span>}
          {crumb.page ? <><span aria-hidden="true"> {CRUMB_SEP} </span><span aria-current="page">{crumb.page}</span></> : null}
        </nav>
      ) : null}
      <Icon name="user" size={16} />
      <strong className="hx-pt-name">{patient.name}</strong>
      <span><b>MRN</b> {patient.mrn}</span>
      {patient.age != null ? <span><b>Age/Sex</b> {patient.age} / {(patient.sex || "")[0]?.toUpperCase()}</span> : null}
      {patient.place ? <span><b>Ward/Bed</b> {patient.place}</span> : null}
      {patient.allergies.length
        ? <span className="hx-pt-allergy"><b>Allergy</b> {patient.allergies.join(", ")}</span>
        : <span className="hx-pt-nka"><b>Allergy</b> None recorded</span>}
      {patient.status ? <span className={`hx-pt-status tone-${patient.status.tone}`}><span aria-hidden="true">{STATUS_GLYPH[patient.status.tone]}</span>{patient.status.text}</span> : null}
    </div>
  );
}

/* ---------------------------------------------------------------- sidebar */

const n = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
/** What each sidebar badge counts, in words (UX-06). The counts themselves are the existing ones. */
const COUNT_MEANING: Record<CountKey, (count: number) => string> = {
  alerts: (c) => `${n(c, "open alert")}`,
  overdue: (c) => `${n(c, "overdue task")}`,
  documents: (c) => `${n(c, "report")} waiting for a person to confirm`,
  labs: (c) => `${n(c, "lab result")} not yet reviewed`,
};

export function Sidebar({ role, counts, patientName, patientPlace, inPatient, open, collapsed, onClose, onToggleCollapsed }: {
  role: AppRole;
  counts: Record<CountKey, number>;
  patientName?: string;
  patientPlace?: string;
  inPatient: boolean;
  open: boolean;
  collapsed: boolean;
  onClose: () => void;
  onToggleCollapsed: () => void;
}) {
  const location = useLocation();
  const tab = new URLSearchParams(location.search).get("tab");

  const visible = NAV_GROUPS
    .map((g) => ({ ...g, items: g.items.filter((i) => canSee(role, i.id)) }))
    .filter((g) => g.items.length);
  const isAdmin = role === "admin";
  const groups: NavGroup[] = isAdmin
    ? ADMIN_NAV.map((g): NavGroup => ({
      id: `admin-${g.title}`, title: g.title, scope: "hospital",
      items: g.items.flatMap(({ id, label }) => {
        const item = ALL_ITEMS.find((i) => i.id === id);
        return item && canSee(role, id) ? [{ ...item, label: label || item.label }] : [];
      }),
    })).filter((g) => g.items.length)
      // No clinical groups for the Admin: on a patient page only the read-only record pages show.
      .concat(visible.filter((g) => g.id === "patient"))
    : visible;
  const hospital = groups.filter((g) => g.scope === "hospital");
  const patient = groups.filter((g) => g.scope === "patient");
  // The key is shown only while a badge it explains is on screen.
  const anyBadge = [...hospital, ...(inPatient ? patient : [])].some((g) => g.items.some((item) => item.count && counts[item.count] > 0));

  const renderGroup = (g: (typeof groups)[number], showTitle: boolean) => (
    <div key={g.id} className="hx-nav-group">
      {showTitle ? <div className="hx-nav-title">{g.title}</div> : null}
      <ul>
        {g.items.map((item) => {
          const active = item.match(location.pathname, tab);
          const count = item.count ? counts[item.count] : 0;
          return (
            <li key={item.id}>
              <Link
                to={item.to}
                className={`hx-nav-item${active ? " active" : ""}`}
                aria-current={active ? "page" : undefined}
                title={collapsed ? item.label : item.hint}
                onClick={onClose}
              >
                <Icon name={item.icon} size={17} />
                <span className="hx-nav-label">{item.label}</span>
                {count ? <span className={`hx-count ${COUNT_TONE[item.count!]}`} title={COUNT_MEANING[item.count!](count)}>{count}<span className="sr-only"> {COUNT_MEANING[item.count!](count).replace(/^\d+ /, "")}</span></span> : null}
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );

  return (
    <>
      {open ? <div className="hx-scrim" onClick={onClose} aria-hidden="true" /> : null}
      <nav className={`hx-side${open ? " open" : ""}${collapsed ? " collapsed" : ""}`} aria-label="Main navigation">
        <div className="hx-side-scroll">
          {hospital.map((g) => renderGroup(g, true))}

          {patient.length && inPatient ? (
            <div className="hx-side-patient">
              <div className="hx-side-patient-head">
                <span className="hx-nav-title">Patient</span>
                <span className="hx-side-patient-name" title={patientName}>{patientName || ""}</span>
                {patientPlace ? <span className="hx-side-patient-place">{patientPlace}</span> : null}
              </div>
              {patient.map((g, i) => renderGroup(g, i > 0))}
            </div>
          ) : null}
          {/* Recent patients, every role, under the hospital links; only on the dashboard (every role's home). The Patients page keeps its Recent tab. */}
          {!collapsed && location.pathname === "/dashboard" ? <RecentPatients showEmpty onOpen={onClose} /> : null}
        </div>
        {anyBadge ? <div className="hx-key" aria-label="What the badge colours mean">
          <span className="hx-key-title">Badge colours</span>
          <span><i className="critical" aria-hidden="true" />Red: open alerts</span>
          <span><i aria-hidden="true" />Blue: items to review</span>
          <span><i className="warning" aria-hidden="true" />Orange: overdue tasks</span>
        </div> : null}
        <button type="button" className="hx-collapse" onClick={onToggleCollapsed} aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}>
          <Icon name={collapsed ? "chevron" : "back"} size={15} />
          <span className="hx-nav-label">Collapse</span>
        </button>
      </nav>
    </>
  );
}

/* ------------------------------------------------------------- page guard */

/** "/" and unknown paths: send each role to its own start page. */
export function RoleHome() {
  const role = currentRole();
  return role ? <Navigate to={ROLES[role].home} replace /> : null;
}

export function NotForRole({ role, page }: { role: AppRole; page: string }) {
  return (
    <div className="page">
      <section className="his-box">
        <h2 className="his-box-title">Not available</h2>
        <p className="his-box-empty">
          {page} is not part of the {ROLES[role].label} view. <Link to={ROLES[role].home}>Go to your start page</Link>.
        </p>
      </section>
    </div>
  );
}

/** A patient page with no patient open (clinical mode never falls back to the demo patient: AZ-12). */
export function NoPatientSelected({ page, listTo }: { page: string; listTo?: string }) {
  return (
    <div className="page">
      <section className="his-box">
        <h2 className="his-box-title">No patient selected</h2>
        <p className="his-box-empty">
          {page} shows one patient's record. {listTo ? <><Link to={listTo}>Open a patient from the Patients list</Link>.</> : "Open a patient's record first."}
        </p>
      </section>
    </div>
  );
}
