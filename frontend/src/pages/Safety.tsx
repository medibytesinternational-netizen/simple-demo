import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { ALERT_TARGET } from "../components/nextStep";
import { get, post } from "../api";
import type { Draft, Meta, Reconciliation } from "../types";
import { DismissFields, dismissReady } from "../features/f05/DismissFields";
import { CATEGORY_LABEL } from "../features/f05/types";
import type { AlertRow, DismissCategory } from "../features/f05/types";
import ReconciliationQueue from "../features/f06/ReconciliationQueue";
import MedicineOrders from "../features/f06/MedicineOrders";
import { DraftReview } from "../components/DraftReview";
import { EvidenceChip } from "../components/Evidence";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import type { Medication } from "../types";
import { Icon } from "../components/icons";
import { Banner, DataTable, EmptyState, MetaChip, Panel, Pill, Skeleton, SummaryPanel, Tabs, Toolbar } from "../components/ui";
import type { Column } from "../components/ui";
import { onlyHolderCan, useCan, usePatientId } from "../session";
import { CopyId, FilterChip, WhoNote } from "../components/ux";

/** The demo rule file shown in the rail. Detection lives in the backend rule engine. */
const RULES: { id: string; check: string; severity: "critical" | "warning" }[] = [
  { id: "R1", check: "Metformin + eGFR < 30", severity: "critical" },
  { id: "R2", check: "Penicillin allergy conflict", severity: "critical" },
  { id: "R3", check: "Unreviewed abnormal result", severity: "warning" },
  { id: "R4", check: "Interacting pair", severity: "critical" },
  { id: "R5", check: "Contradicting allergy notes", severity: "critical" },
  { id: "R6", check: "Unresolved plan action", severity: "warning" },
];

const MED_COLUMNS: Column<Medication>[] = [
  { key: "drug", header: "Drug", sort: (med) => med.drug, cell: (med) => <span className="cell-strong">{med.drug}</span> },
  { key: "dose", header: "Dose", cell: (med) => <span className="mono">{med.dose}</span> },
  { key: "route", header: "Route", cell: (med) => med.route },
  { key: "frequency", header: "Frequency", cell: (med) => med.frequency },
  { key: "indication", header: "Indication", cell: (med) => med.indication || <span className="muted">not documented</span> },
];

export function SafetyPage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "meds" ? "meds" : "alerts";
  const queryClient = useQueryClient();
  const patientId = usePatientId();
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta"), refetchInterval: 30000 });
  const activeEncounterId = meta.data?.encounter.id ?? "";
  const [dismissing, setDismissing] = useState<AlertRow | null>(null);
  const [reason, setReason] = useState("");
  const [category, setCategory] = useState<DismissCategory | "">("");
  const [error, setError] = useState("");
  const [compact, setCompact] = useState(true);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [sev, setSev] = useState<"all" | "critical" | "warning">("all"); // UX-12: the counters filter the alerts already loaded
  const canAcknowledge = useCan("acknowledge_alert");
  const canAcknowledgeCritical = useCan("acknowledge_critical_alert");
  const canDismiss = useCan("dismiss_alert");
  const canReconcile = useCan("reconcile");

  const alerts = useQuery<{ alerts: AlertRow[]; open_count: number }>({
    queryKey: ["alerts"],
    queryFn: () => get("/alerts"),
  });
  const reconciliation = useQuery<Reconciliation>({
    queryKey: ["reconciliation", patientId, activeEncounterId],
    queryFn: () => get(`/medications/reconciliation?encounter_id=${encodeURIComponent(activeEncounterId)}`),
    enabled: tab === "meds" && !!patientId && !!activeEncounterId,
  });
  const reconDrafts = useQuery<{ drafts: Draft[] }>({
    queryKey: ["drafts", patientId, activeEncounterId, "F6"],
    queryFn: () => get(`/drafts?feature=F6&limit=1&encounter_id=${encodeURIComponent(activeEncounterId)}`),
    enabled: tab === "meds" && !!patientId && !!activeEncounterId,
  });

  const acknowledge = useMutation({
    mutationFn: (id: string) => post(`/alerts/${id}/acknowledge`),
    onSuccess: () => queryClient.invalidateQueries(),
    onError: (err: any) => setError(String(err?.message || err)),
  });
  const dismiss = useMutation({
    mutationFn: ({ id, reason, category }: { id: string; reason: string; category: DismissCategory }) =>
      post(`/alerts/${id}/dismiss`, { reason, category }),
    onSuccess: () => {
      setDismissing(null);
      setReason("");
      setCategory("");
      setError("");
      queryClient.invalidateQueries();
    },
    onError: (err: any) => setError(String(err?.message || err)),
  });
  const explain = useMutation({
    mutationFn: () => post<any>(`/medications/reconciliation/generate?encounter_id=${encodeURIComponent(activeEncounterId)}`),
    onSuccess: () => queryClient.invalidateQueries(),
    onError: (err: any) => setError(String(err?.message || err)),
  });

  const open = alerts.data?.alerts.filter((alert) => alert.status === "open") || [];
  const closed = alerts.data?.alerts.filter((alert) => alert.status !== "open") || [];
  const latestRecon = reconDrafts.data?.drafts?.[0];

  const criticalOpen = open.filter((alert) => alert.severity === "critical").length;
  const shown = open.filter((alert) => sev === "all" || alert.severity === sev);
  const discrepancyCount = reconciliation.data?.discrepancies.length ?? 0;

  // UX-37: who can act on an alert (the same rules as the buttons), and a one-line view that expands on click.
  const canAct = (alert: AlertRow) => (canAcknowledge && (alert.severity !== "critical" || canAcknowledgeCritical)) || canDismiss;
  const toggleOpen = (id: string) => setExpanded((cur) => { const next = new Set(cur); if (next.has(id)) next.delete(id); else next.add(id); return next; });

  const renderAlert = (alert: AlertRow) => {
    const tone = alert.severity === "critical" ? "critical" : "warning";
    const acking = acknowledge.isPending && acknowledge.variables === alert.id;
    const isOpen = !compact || expanded.has(alert.id);
    return (
      <article className={`alert-card ${tone}${compact && !isOpen ? " is-compact" : ""}`} key={alert.id} aria-labelledby={`alert-${alert.id}`}>
        <span className="alert-icon" aria-hidden="true"><Icon name="alert" size={20} /></span>
        {compact ? (
          <button type="button" className="alert-line" aria-expanded={isOpen} aria-controls={`alert-body-${alert.id}`} onClick={() => toggleOpen(alert.id)}>
            <Pill tone={tone} dot>{alert.severity}</Pill>
            <span className="alert-line-title" id={`alert-${alert.id}`}>{alert.title}</span>
            <MetaChip icon="safety" title="Safety rule">Rule {alert.rule_id}</MetaChip>
            <span className="alert-caret" aria-hidden="true">{isOpen ? "\u25B2" : "\u25BC"}</span>
          </button>
        ) : (
          <div className="alert-head">
            <Pill tone={tone} dot>{alert.severity}</Pill>
            <MetaChip icon="safety" title="Safety rule">Rule {alert.rule_id}</MetaChip>
          </div>
        )}
        {isOpen ? (
          <div id={`alert-body-${alert.id}`} className="alert-body">
            {compact ? null : <h3 className="alert-title" id={`alert-${alert.id}`}>{alert.title}</h3>}
            <p className="alert-explanation">{alert.explanation}</p>
            {alert.evidence_event_ids.length ? (
              <div className="pill-row">
                {alert.evidence_event_ids.map((id) => <EvidenceChip key={id} eventIds={[id]} label="evidence" />)}
              </div>
            ) : null}
            <div className="alert-action">
              <span className="alert-action-label">Recommended action</span>
              {alert.recommended_action}
            </div>
            <div className="button-row alert-buttons">
              {canAcknowledge && (alert.severity !== "critical" || canAcknowledgeCritical) ? (
                <button className="btn btn-sm btn-primary" onClick={() => acknowledge.mutate(alert.id)} disabled={acknowledge.isPending} aria-busy={acking || undefined}>
                  {acking ? <span className="spinner" /> : <Icon name="check" size={14} />}
                  Acknowledge
                </button>
              ) : null}
              {canDismiss ? (
                <button className="btn btn-danger btn-sm" onClick={() => { setDismissing(alert); setReason(""); setCategory(""); }}>
                  Dismiss with reason
                </button>
              ) : null}
              {ALERT_TARGET[alert.rule_id] ? (
                <Link className="btn btn-ghost btn-sm" to={ALERT_TARGET[alert.rule_id].to}>
                  {ALERT_TARGET[alert.rule_id].label} {"\u2192"}
                </Link>
              ) : null}
              <CopyId value={alert.id} />
            </div>
            {/* UX-29: a role that may acknowledge alerts, but not critical ones, is told who does (from the permission table). */}
            {meta.data && canAcknowledge && alert.severity === "critical" && !canAcknowledgeCritical
              ? <WhoNote>{onlyHolderCan("acknowledge_critical_alert", "acknowledge a critical alert")}</WhoNote> : null}
          </div>
        ) : null}
      </article>
    );
  };

  return (
    <div className="page pg-safety">
      <PageHeader
        title={tab === "meds" ? "Medication reconciliation" : "Clinical alerts"}
        description={tab === "meds"
          ? "Medicines the patient takes at home compared with current hospital orders. Differences are found by fixed rules."
          : "Safety rules check medicines, results and records. Acknowledge an alert, or dismiss it with a category and a written reason. An alert closes by itself when the problem is no longer true."}
      />

      <Tabs
        label="Safety views"
        value={tab}
        onSelect={(key) => setParams({ tab: key })}
        items={[
          { key: "alerts", label: "Clinical alerts", count: open.length, countTone: "critical" },
          { key: "meds", label: "Medication reconciliation" },
        ]}
      />

      {error ? <Banner tone="danger" role="alert">{error}</Banner> : null}

      {tab === "alerts" ? (
        <div className="with-rail">
          <div className="section">
            <Toolbar bare label="Alert actions">
              <div className="chip-row" role="group" aria-label="Filter the open alerts">
                <FilterChip label="Open" count={open.length} active={sev === "all"} onClick={() => setSev("all")} />
                <FilterChip label="Critical" tone="critical" count={criticalOpen} active={sev === "critical"} onClick={() => setSev(sev === "critical" ? "all" : "critical")} />
                <FilterChip label="Warning" tone="warning" count={open.length - criticalOpen} active={sev === "warning"} onClick={() => setSev(sev === "warning" ? "all" : "warning")} />
              </div>
              <button type="button" className="btn btn-sm btn-ghost alert-view-toggle" aria-pressed={compact} onClick={() => setCompact((v) => !v)}>
                {compact ? "Show full cards" : "Compact view"}
              </button>
            </Toolbar>
            {meta.data && !canAcknowledge && open.length ? <WhoNote>{onlyHolderCan("acknowledge_alert", "acknowledge an alert")}</WhoNote> : null}
            {open.length && !shown.length ? <p className="his-box-empty">No {sev} alerts. Click the chip again to see every open alert.</p> : null}

            {alerts.isLoading ? <Skeleton variant="rows" count={3} /> : null}
            {!open.length && !alerts.isLoading ? (
              <Panel>
                <EmptyState icon="check" title="No open alerts.">
                  Safety checks run by themselves when orders, results or signed notes change.
                </EmptyState>
              </Panel>
            ) : null}

            {open.length ? (
              <div className="alert-list">
                {([
                  { key: "act", title: "You can act on these", sub: "Acknowledge, or dismiss with a reason, where your role allows.", list: shown.filter(canAct) },
                  { key: "aware", title: "For awareness", sub: `Your role cannot act on these. ${onlyHolderCan("acknowledge_critical_alert", "acknowledge a critical alert")}`, list: shown.filter((a) => !canAct(a)) },
                ]).filter((g) => g.list.length).map((g) => (
                  <section key={g.key} aria-labelledby={`alert-group-${g.key}`}>
                    <h3 className="alert-group-title" id={`alert-group-${g.key}`}>{g.title} <span className="muted">({g.list.length})</span></h3>
                    <p className="alert-group-sub">{g.sub}</p>
                    {g.list.map(renderAlert)}
                  </section>
                ))}
              </div>
            ) : null}

            {closed.length ? (
              <Panel title="Resolved and dismissed" count={closed.length} sub="Closed automatically by the rules, acknowledged, or dismissed with a reason.">
                <DataTable<AlertRow>
                  caption="Resolved and dismissed alerts"
                  rows={closed}
                  rowKey={(alert) => alert.id}
                  columns={[
                    {
                      key: "status", header: "Status", sort: (alert) => alert.status,
                      cell: (alert) => (
                        <Pill tone={alert.status === "dismissed" ? "warning" : "success"}>
                          {alert.status === "resolved" ? "closed automatically" : alert.status}
                        </Pill>
                      ),
                    },
                    { key: "rule", header: "Rule", sort: (alert) => alert.rule_id, cell: (alert) => <span className="mono">{alert.rule_id}</span> },
                    {
                      key: "title", header: "Alert", sort: (alert) => alert.title,
                      cell: (alert) => (
                        <>
                          <div className="cell-strong">{alert.title}</div>
                          {alert.status === "resolved" && alert.resolution ? <div className="cell-sub">{alert.resolution}</div> : null}
                        </>
                      ),
                    },
                    {
                      key: "by", header: "By",
                      cell: (alert) => alert.dismissed_by || alert.acknowledged_by || (alert.status === "resolved" ? "Rules engine" : ""),
                    },
                    {
                      key: "category", header: "Category",
                      cell: (alert) => alert.dismissal_category ? CATEGORY_LABEL[alert.dismissal_category] : <span className="muted">None</span>,
                    },
                    {
                      key: "reason", header: "Reason",
                      cell: (alert) => alert.dismissal_reason ? <span className="cell-action-text">{alert.dismissal_reason}</span> : <span className="muted">None</span>,
                    },
                  ]}
                />
              </Panel>
            ) : null}
          </div>

          <aside className="rail rail-sticky">
            <Panel title="How alerts work" padded>
              <div className="rail-copy">
                <p>The rule engine owns detection. MediBytes Analysis receives the rule result and evidence, and may not add a new alert or change severity.</p>
                <p>Alerts remain grounded in documented clinical rules and evidence.</p>
              </div>
            </Panel>
            <Panel
              title="Clinical safety rules"
              count={`${RULES.length} rules`}
              footer="MediBytes Analysis receives this result and its evidence. It cannot add a rule, change severity or mark the alert resolved."
            >
              <table className="table rule-table">
                <caption className="sr-only">Clinical safety rules</caption>
                <thead><tr><th>Rule</th><th>Checks</th><th>Severity</th></tr></thead>
                <tbody>
                  {RULES.map((rule) => (
                    <tr key={rule.id}>
                      <td className="mono">{rule.id}</td>
                      <td>{rule.check}</td>
                      <td><Pill tone={rule.severity}>{rule.severity}</Pill></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Panel>
          </aside>
        </div>
      ) : (
        <div className="meds-stack">
          {reconciliation.isError ? <Banner tone="danger" role="alert">Medication reconciliation results could not be loaded. Retry after the patient record is available.</Banner> : null}
          <SummaryPanel
            id="safety-meds"
            title={(
              <span className="recon-summary">
                <span>Deterministic discrepancies</span>
                <span className="recon-summary-text">{reconciliation.data?.summary || "Comparing home list with current orders"}</span>
              </span>
            )}
            items={[
              { label: "Home medicines", value: reconciliation.data?.home_medications.length ?? 0, note: "Taken before admission" },
              { label: "Current orders", value: reconciliation.data?.current_medications.length ?? 0, note: "Active in hospital" },
              { label: "Differences found", value: discrepancyCount, tone: discrepancyCount ? "warning" : "success", note: "Found by fixed rules" },
            ]}
            actions={canReconcile && (
              <button className="btn btn-primary btn-sm" onClick={() => explain.mutate()} disabled={explain.isPending || reconciliation.isLoading || reconciliation.isError || !activeEncounterId} aria-busy={explain.isPending || undefined}>
                {explain.isPending ? <><span className="spinner" /> Drafting…</> : <><Icon name="spark" size={14} /> Generate explanation</>}
              </button>
            )}
          />

          <div className="split-even">
            <Panel title="Home medicines" count={reconciliation.data?.home_medications.length ?? 0} sub="What the patient takes at home">
              <DataTable<Medication>
                caption="Home medicines"
                columns={MED_COLUMNS}
                rows={reconciliation.data?.home_medications ?? []}
                rowKey={(med) => med.event_id}
                loading={reconciliation.isLoading}
                empty={<EmptyState icon="pill" title="No home medicines recorded." />}
              />
            </Panel>
            <Panel title="Current inpatient plan" count={reconciliation.data?.current_medications.length ?? 0} sub="Active hospital orders">
              <DataTable<Medication>
                caption="Current inpatient plan"
                columns={MED_COLUMNS}
                rows={reconciliation.data?.current_medications ?? []}
                rowKey={(med) => med.event_id}
                loading={reconciliation.isLoading}
                empty={<EmptyState icon="pill" title="No active orders.">Orders placed below appear here.</EmptyState>}
              />
            </Panel>
          </div>

          <ReconciliationQueue />
          <MedicineOrders />

          {latestRecon ? <DraftReview draft={latestRecon} /> : null}
        </div>
      )}

      {dismissing ? (
        <Modal
          title="Dismiss alert with reason"
          onClose={() => setDismissing(null)}
          footer={
            <>
              <button className="btn" onClick={() => setDismissing(null)}>Cancel</button>
              <button
                className="btn btn-danger"
                disabled={!dismissReady(category, reason) || dismiss.isPending}
                onClick={() => category && dismiss.mutate({ id: dismissing.id, reason, category })}
                aria-busy={dismiss.isPending || undefined}
              >
                {dismiss.isPending ? <><span className="spinner" /> Dismissing…</> : "Dismiss alert"}
              </button>
            </>
          }
        >
          <div className="small muted mb-2">{dismissing.title}</div>
          <DismissFields category={category} reason={reason} onCategory={setCategory} onReason={setReason} />
        </Modal>
      ) : null}
    </div>
  );
}
