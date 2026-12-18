import { useMemo, useState, type KeyboardEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ALL_ITEMS, COUNT_TONE, NAV_GROUPS, type CountKey, type NavItem } from "./modules";
import { usePatientDirectory, type DirectoryRow } from "./patientDirectory";
import { useRecentIds } from "./useRecents";
import { useCan, usePatientId } from "../session";
import { useOpenChart } from "./openChart";
import { Icon } from "./icons";
import { useDialog } from "./ui/useDialog";
import { canSee, type AppRole } from "./roles";

/** UX-11: quick actions only open an existing page (and focus its existing form). Each needs the same permission as the form itself. */
const QUICK_ACTIONS = [
  { id: "dose", label: "Record a dose", perm: "give_medicine", page: "meds", to: "/safety?tab=meds", hint: "Medicine check, then the dose button", words: "record dose give medicine administer" },
  { id: "reading", label: "Record a reading", perm: "record_reading", page: "icu", to: "/notes?tab=icu", hint: "ICU flow sheet, Record a reading", words: "record reading vital signs heart rate" },
  { id: "upload", label: "Upload a report", perm: "upload_document", page: "inbound", to: "/documents?tab=inbound", hint: "Inbound reports, upload", words: "upload report document scan" },
  { id: "consent", label: "Record consent", perm: "consent", page: "round", to: "/notes?tab=round", hint: "Ward round, Record consent", words: "record consent patient consents" },
  { id: "draft", label: "Generate a draft", perm: "clinical_draft", page: "round", to: "/notes?tab=round", hint: "Ward round, step 1 Input", words: "generate draft note ward round" },
];

function matches(item: NavItem & { group?: string }, q: string) {
  const hay = [item.label, item.hint, item.group || "", ...(item.keywords || [])].join(" ").toLowerCase();
  return q.split(/\s+/).every((word) => hay.includes(word));
}

/** Move focus between tiles like a grid: left/right by one, up/down to the nearest tile in the next row. */
function moveFocus(e: KeyboardEvent<HTMLElement>, root: HTMLElement | null) {
  if (!root || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
  const tiles = Array.from(root.querySelectorAll<HTMLElement>(".lp-tile"));
  const index = tiles.indexOf(document.activeElement as HTMLElement);
  if (index < 0) {
    if (e.key === "ArrowDown" && tiles[0]) { e.preventDefault(); tiles[0].focus(); }
    return;
  }
  e.preventDefault();
  if (e.key === "ArrowLeft") return tiles[Math.max(0, index - 1)]?.focus();
  if (e.key === "ArrowRight") return tiles[Math.min(tiles.length - 1, index + 1)]?.focus();
  const here = tiles[index].getBoundingClientRect();
  const down = e.key === "ArrowDown";
  let best: HTMLElement | null = null;
  let bestScore = Infinity;
  for (const tile of tiles) {
    const r = tile.getBoundingClientRect();
    const dy = down ? r.top - here.top : here.top - r.top;
    if (dy <= 4) continue;
    const score = dy * 1000 + Math.abs(r.left - here.left);
    if (score < bestScore) { bestScore = score; best = tile; }
  }
  if (best) best.focus();
  else if (!down) root.querySelector<HTMLInputElement>(".launchpad-search input")?.focus();
}

export function Launchpad({ role, counts, onClose }: { role: AppRole; counts: Record<CountKey, number>; onClose: () => void }) {
  const ref = useDialog<HTMLDivElement>(onClose, { initialFocus: ".launchpad-search input", lockScroll: true });
  const location = useLocation();
  const navigate = useNavigate();
  const tab = new URLSearchParams(location.search).get("tab");
  const directory = usePatientDirectory();
  const openChart = useOpenChart();
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const recentIds = useRecentIds();
  // The sidebar counts belong to the patient who is open now, so only that patient's rows may show them (no extra requests).
  const openPatientId = usePatientId();
  const can = {
    give_medicine: useCan("give_medicine"), record_reading: useCan("record_reading"), upload_document: useCan("upload_document"),
    consent: useCan("consent"), clinical_draft: useCan("clinical_draft"),
  } as Record<string, boolean>;

  const visible = useMemo(
    () => NAV_GROUPS.map((g) => ({ ...g, items: g.items.filter((item) => canSee(role, item.id)) })).filter((g) => g.items.length),
    [role],
  );
  const groups = useMemo(() => {
    if (!q) return visible;
    return visible.map((g) => ({ ...g, items: g.items.filter((item) => matches({ ...item, group: g.title }, q)) })).filter((g) => g.items.length);
  }, [q, visible]);
  const patients = useMemo(
    () => (q ? directory.rows.filter((r) => r.name.toLowerCase().includes(q) || r.mrn.toLowerCase().includes(q)).slice(0, 6) : []),
    [q, directory.rows],
  );

  const recents = useMemo(
    () => recentIds.map((id) => directory.rows.find((r) => r.id === id)).filter((r): r is DirectoryRow => !!r),
    [recentIds, directory.rows],
  );
  const quick = useMemo(
    () => QUICK_ACTIONS.filter((a) => can[a.perm] && canSee(role, a.page) && (!q || q.split(/\s+/).every((w) => (a.label + " " + a.words).toLowerCase().includes(w)))),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [q, role, can.give_medicine, can.record_reading, can.upload_document, can.consent, can.clinical_draft],
  );
  // "Patient > page": the first words name a patient, the rest name one of the pages this role may open.
  const patientPages = useMemo(() => {
    if (!q) return [];
    const pages = visible.filter((g) => g.scope === "patient").flatMap((g) => g.items.map((item) => ({ ...item, group: g.title })));
    const words = q.split(/\s+/);
    for (let i = words.length; i >= 1; i--) {
      const who = words.slice(0, i).join(" ");
      const rest = words.slice(i).join(" ");
      const people = directory.rows.filter((r) => r.chartAvailable && (r.name.toLowerCase().includes(who) || r.mrn.toLowerCase().includes(who))).slice(0, rest ? 3 : 1);
      if (!people.length) continue;
      const hit = pages.filter((item) => !rest || matches(item, rest)).slice(0, 6);
      return people.flatMap((p) => hit.map((item) => ({ p, item })));
    }
    return [];
  }, [q, visible, directory.rows]);

  const openPatient = (id: string, chart: boolean) => {
    onClose();
    if (chart) openChart(id);
    else navigate(`/patients?patient=${encodeURIComponent(id)}`);
  };
  const openFirst = () => {
    const first = ALL_ITEMS.find((item) => canSee(role, item.id) && matches(item, q));
    if (q && first) { onClose(); navigate(first.to); return; }
    if (patients[0]) openPatient(patients[0].id, patients[0].chartAvailable);
  };

  return (
    <div ref={ref} className="launchpad" role="dialog" aria-modal="true" aria-label="Search pages and patients" tabIndex={-1} onKeyDown={(e) => moveFocus(e, ref.current)}>
      <div className="launchpad-top">
        <div className="launchpad-search" role="search">
          <Icon name="search" size={18} />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); openFirst(); } }}
            placeholder="Search pages or patients"
            aria-label="Search pages or patients"
          />
        </div>
        <button type="button" className="chrome-btn icon-only launchpad-close" onClick={onClose} aria-label="Close search">
          <Icon name="close" size={18} />
        </button>
      </div>

      <div className="launchpad-body" onClick={(e) => { if (e.target === e.currentTarget || (e.target as HTMLElement).classList.contains("launchpad-inner")) onClose(); }}>
        <div className="launchpad-inner">
          {!q && recents.length ? (
            <section aria-labelledby="lp-recents">
              <h2 className="lp-group-title" id="lp-recents">Recent patients</h2>
              <div className="lp-grid">
                {recents.map((p) => (
                  <button type="button" key={p.id} className="lp-tile" onClick={() => openPatient(p.id, p.chartAvailable)}>
                    <span className="lp-icon" aria-hidden="true"><Icon name="user" size={22} /></span>
                    <span className="lp-label">{p.name}</span>
                    <span className="lp-hint">{p.mrn}{p.ward ? ` \u00B7 ${p.ward} \u00B7 ${p.bed}` : ""} &middot; {p.status}</span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {patients.length ? (
            <section aria-labelledby="lp-patients">
              <h2 className="lp-group-title" id="lp-patients">Patients</h2>
              <div className="lp-grid">
                {patients.map((p) => (
                  <button type="button" key={p.id} className="lp-tile" onClick={() => openPatient(p.id, p.chartAvailable)}>
                    <span className="lp-icon" aria-hidden="true"><Icon name="user" size={22} /></span>
                    <span className="lp-label">{p.name}</span>
                    <span className="lp-hint">{p.mrn}{p.ward ? ` · ${p.ward} · ${p.bed}` : ""} · {p.chartAvailable ? "Open chart" : "Summary"}</span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {patientPages.length ? (
            <section aria-labelledby="lp-patient-pages">
              <h2 className="lp-group-title" id="lp-patient-pages">Patient &rsaquo; page</h2>
              <div className="lp-grid">
                {patientPages.map(({ p, item }) => {
                  const count = item.count && p.id === openPatientId ? counts[item.count] : 0;
                  return (
                    <button type="button" key={`${p.id}-${item.id}`} className="lp-tile" aria-label={count ? `${p.name}, ${item.label}, ${count}` : undefined} onClick={() => { onClose(); openChart(p.id, item.to); }}>
                      <span className="lp-icon" aria-hidden="true"><Icon name={item.icon} size={22} /></span>
                      {count ? <span className={`lp-count ${COUNT_TONE[item.count!]}`} aria-hidden="true">{count}</span> : null}
                      <span className="lp-label">{p.name} &rsaquo; {item.label}</span>
                      <span className="lp-hint">{item.hint}</span>
                    </button>
                  );
                })}
              </div>
            </section>
          ) : null}

          {quick.length ? (
            <section aria-labelledby="lp-quick">
              <h2 className="lp-group-title" id="lp-quick">Quick actions</h2>
              <div className="lp-grid">
                {quick.map((a) => (
                  <button type="button" key={a.id} className="lp-tile" onClick={() => { onClose(); navigate(a.to, { state: { quick: a.id } }); }}>
                    <span className="lp-icon" aria-hidden="true"><Icon name="plus" size={22} /></span>
                    <span className="lp-label">{a.label}</span>
                    <span className="lp-hint">{a.hint}. Nothing is saved until you press that form's own button.</span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {groups.map((group) => (
            <section key={group.id} aria-labelledby={`lp-${group.id}`}>
              <h2 className="lp-group-title" id={`lp-${group.id}`}>{group.title}</h2>
              <div className="lp-grid">
                {group.items.map((item) => {
                  const count = item.count ? counts[item.count] : 0;
                  const active = item.match(location.pathname, tab);
                  return (
                    <Link key={item.id} to={item.to} className={`lp-tile ${active ? "active" : ""}`} aria-current={active ? "page" : undefined}
                      aria-label={count ? `${item.label}, ${count}` : undefined} onClick={onClose}>
                      <span className="lp-icon" aria-hidden="true"><Icon name={item.icon} size={22} /></span>
                      {count ? <span className={`lp-count ${COUNT_TONE[item.count!]}`} aria-hidden="true">{count}</span> : null}
                      <span className="lp-label">{item.label}</span>
                      <span className="lp-hint">{item.hint}</span>
                    </Link>
                  );
                })}
              </div>
            </section>
          ))}

          {!groups.length && !patients.length && !quick.length && !patientPages.length ? (
            <div className="lp-empty" role="status">
              <strong>Nothing matches "{query}"</strong>
              Try alerts, discharge, labs or a patient name.
            </div>
          ) : null}
        </div>
      </div>

      <div className="launchpad-foot" aria-hidden="true">
        <span><kbd>Esc</kbd> close</span>
        <span><kbd>&larr;</kbd> <kbd>&rarr;</kbd> <kbd>&uarr;</kbd> <kbd>&darr;</kbd> move</span>
        <span><kbd>Enter</kbd> open</span>
        <span><kbd>Ctrl</kbd> <kbd>K</kbd> open from anywhere</span>
      </div>
    </div>
  );
}
