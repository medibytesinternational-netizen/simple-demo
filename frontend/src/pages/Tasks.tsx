import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { get, patch, post } from "../api";
import { formatHospitalDateTime } from "../dates";
import type { AppTask, Meta } from "../types";
import { useEvidence } from "../components/Evidence";
import { ReasonForm } from "../features/f15/ReasonForm";
import type { ReasonTarget } from "../features/f15/types";
import { Banner, Skeleton } from "../components/ui";
import { NextStepCta } from "../components/NextStepCta";
import { STAFF } from "../components/roles";
import { useCan } from "../session";
import { FilterChip } from "../components/ux";
import { PageLink } from "../components/PageLink";
import { sentenceCase } from "../components/sentenceCase";
import { SortTh, TableToolbar, useTable } from "../components/tableTools";
import { DEMO_MODE } from "../demo/config";

const CATEGORIES: { key: string; label: string }[] = [
  { key: "general", label: "General" },
  { key: "lab", label: "Lab report" },
  { key: "ct", label: "CT scan" },
  { key: "mri", label: "MRI" },
  { key: "xray", label: "X-ray" },
  { key: "ultrasound", label: "Ultrasound" },
  { key: "ecg", label: "ECG" },
];
const CATEGORY_LABEL = Object.fromEntries(CATEGORIES.map((c) => [c.key, c.label]));
const ROLE_LABEL: Record<string, string> = Object.fromEntries(STAFF.map((s) => [s.role, s.label]));
const TASK_ROLES = ["senior_doctor", "junior_doctor", "nurse"];
/** AZ-10: staff the form may assign to, from this hospital's server-side directory (GET /api/task-assignees). */
type Assignee = { id: string; name: string; role: string };

const STATUS_LABEL: Record<string, string> = {
  proposed: "PROPOSED",
  accepted: "ASSIGNED",
  acknowledged: "ACKNOWLEDGED",
  in_progress: "IN PROGRESS",
  completed: "DONE",
  cancelled: "CANCELLED",
};

type View = "open" | "done" | "all";
type Chip = "urgent" | "overdue" | null;

const isUrgent = (t: AppTask) => t.priority === "urgent" || t.priority === "critical";
const isOpen = (t: AppTask) => !["completed", "cancelled"].includes(t.status);
const due = (v?: string | null) =>
  v ? formatHospitalDateTime(v, "en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "-";

export function TasksPage() {
  const queryClient = useQueryClient();
  const { showEvent } = useEvidence();
  const meta = useQuery<Meta>({ queryKey: ["meta"], queryFn: () => get<Meta>("/meta") });
  const tasks = useQuery<{ tasks: AppTask[] }>({ queryKey: ["tasks"], queryFn: () => get("/tasks") });

  const role = meta.data?.user?.role || "";
  const me = meta.data?.user?.name || "";
  const canManage = useCan("manage_task");
  const canAccept = useCan("accept_tasks") || canManage;
  const canWork = useCan("work_task");
  // Admin (no task work) and task managers see every task; staff work only the tasks given to their role.
  const seesAll = canManage || !canWork;
  // Tasks with no clinical role (a pharmacist's name, say) are worked by the task manager, as on the server.
  const isOwn = (t: AppTask) =>
    t.assignee_role === role || t.assigned_to === me || (canManage && !TASK_ROLES.includes(t.assignee_role || ""));

  // assignment form (task managers only)
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");
  const staffList = useQuery<{ staff: Assignee[] }>({
    queryKey: ["task-assignees"], queryFn: () => get("/task-assignees"), enabled: canManage,
  });
  const assignable = staffList.data?.staff || [];
  const [picked, setAssignee] = useState("");
  const assignee = assignable.some((s) => s.id === picked) ? picked : assignable[0]?.id || "";
  const [category, setCategory] = useState("general");
  const [priority, setPriority] = useState<"routine" | "urgent" | "critical">("routine");
  const [dueHours, setDueHours] = useState(4);

  const [view, setView] = useState<View>("open");
  const [chip, setChip] = useState<Chip>(null); // UX-12: a counter used as a filter on the rows already loaded
  const [roleFilter, setRoleFilter] = useState<"all" | "senior_doctor" | "junior_doctor" | "nurse">("all");
  const [reasonFor, setReasonFor] = useState<ReasonTarget | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const done = (message: string) => () => {
    setError("");
    setNotice(message);
    setReasonFor(null);
    queryClient.invalidateQueries();
  };
  const failed = (err: unknown) => setError(String((err as Error)?.message || err));

  const create = useMutation({
    mutationFn: () => {
      return post("/tasks", {
        title: title.trim(),
        detail: detail.trim(),
        assignee_user_id: assignee, // AZ-10: the server takes the name and role from the staff directory
        category,
        priority,
        due_in_hours: dueHours,
      });
    },
    onSuccess: () => {
      setTitle("");
      setDetail("");
      setPriority("routine");
      done("Task assigned.")();
    },
    onError: failed,
  });
  const status = useMutation({
    mutationFn: ({ id, to }: { id: string; to: string }) =>
      to === "acknowledged" ? post(`/tasks/${id}/acknowledge`, {}) : patch(`/tasks/${id}`, { status: to }),
    onSuccess: (_d, v) => done(v.to === "completed" ? "Task completed and added to the patient chart." : "Task updated.")(),
    onError: failed,
  });
  const urgent = useMutation({
    mutationFn: (id: string) => post(`/tasks/${id}/urgent`, {}),
    onSuccess: done("Marked urgent and moved to the top of the queue."),
    onError: failed,
  });
  const escalate = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) => post(`/tasks/${id}/escalate`, { reason }),
    onSuccess: done("Escalation recorded."),
    onError: failed,
  });
  const reopen = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) => post(`/tasks/${id}/reopen`, { reason }),
    onSuccess: done("Task reopened."),
    onError: failed,
  });
  const busy = create.isPending || status.isPending || urgent.isPending || escalate.isPending || reopen.isPending;

  // The server already filters by role and returns queue order (bumped, urgent, earliest due).
  const all = tasks.data?.tasks ?? [];
  const rows = all
    .filter((t) => (view === "open" ? isOpen(t) : view === "done" ? !isOpen(t) : true))
    .filter((t) => roleFilter === "all" || t.assignee_role === roleFilter)
    .filter((t) => chip === null || (isOpen(t) && (chip === "urgent" ? isUrgent(t) : !!t.is_overdue)));
  const openCount = all.filter(isOpen).length;
  const urgentCount = all.filter((t) => isOpen(t) && isUrgent(t)).length;
  const overdueCount = all.filter((t) => isOpen(t) && t.is_overdue).length;

  // UX-13/15/16: filter box, column filters and sorting on the rows already loaded; needs-action rows first.
  const PRIORITY_RANK: Record<string, number> = { critical: 0, urgent: 1 };
  const table = useTable(rows, {
    search: (t) => `${t.title} ${t.detail || ""} ${t.assigned_to || ""}`,
    filters: [
      { key: "type", label: "Type", get: (t) => CATEGORY_LABEL[t.category || "general"] || t.category },
      { key: "role", label: "Assigned role", get: (t) => ROLE_LABEL[t.assignee_role || ""] || null },
      { key: "status", label: "Status", get: (t) => STATUS_LABEL[t.status] || t.status },
    ],
    sorts: {
      priority: (t) => PRIORITY_RANK[t.priority] ?? 2,
      type: (t) => CATEGORY_LABEL[t.category || "general"] || t.category,
      task: (t) => t.title,
      assigned: (t) => t.assigned_to,
      due: (t) => (t.due_at ? new Date(t.due_at).getTime() : null),
      status: (t) => STATUS_LABEL[t.status] || t.status,
    },
    needsFirst: (t) => (!isOpen(t) ? 3 : t.is_overdue ? 0 : isUrgent(t) ? 1 : 2),
  }, { priority: "Priority", type: "Type", task: "Task", assigned: "Assigned to", due: "Due", status: "Status" });

  const pick = (next: Exclude<Chip, null>) => { setView("open"); setChip(chip === next ? null : next); };

  const actions = (t: AppTask) => {
    const out: JSX.Element[] = [];
    if (t.status === "proposed" && canAccept) out.push(<button key="a" className="btn btn-sm btn-primary" onClick={() => status.mutate({ id: t.id, to: "accepted" })}>Accept</button>);
    const works = canWork && isOwn(t);
    if (t.status === "accepted" && works) out.push(<button key="k" className="btn btn-sm btn-primary" onClick={() => status.mutate({ id: t.id, to: "acknowledged" })}>Acknowledge</button>);
    if (t.status === "acknowledged" && works) out.push(<button key="s" className="btn btn-sm btn-primary" onClick={() => status.mutate({ id: t.id, to: "in_progress" })}>Start</button>);
    if ((t.status === "acknowledged" || t.status === "in_progress") && works) out.push(<button key="c" className="btn btn-sm btn-primary" onClick={() => status.mutate({ id: t.id, to: "completed" })}>Complete</button>);
    if (isOpen(t) && canManage && !(isUrgent(t) && all.filter(isOpen)[0]?.id === t.id)) {
      out.push(<button key="u" className="btn btn-sm tk-urgent-btn" onClick={() => urgent.mutate(t.id)} title="Mark urgent and move to the top of the queue">Urgent</button>);
    }
    if (isOpen(t) && canManage) out.push(<button key="e" className="btn btn-sm" onClick={() => setReasonFor({ id: t.id, mode: "escalate" })}>Escalate</button>);
    if (t.status === "completed" && t.completion_event_id) out.push(<button key="v" className="btn btn-sm" onClick={() => showEvent(t.completion_event_id!)}>In chart</button>);
    if (!isOpen(t) && works) out.push(<button key="r" className="btn btn-sm" onClick={() => setReasonFor({ id: t.id, mode: "reopen" })}>Reopen</button>);
    return out;
  };

  return (
    <div className="page dc-his tk-page">
      <section className="dc-form" aria-label="Task header">
        <div className="dc-form-top">
          <div className="chip-row" role="group" aria-label="Filter the task list">
            <FilterChip label="Open" count={openCount} active={view === "open" && chip === null} onClick={() => { setView("open"); setChip(null); }} />
            <FilterChip label="Urgent / critical" tone="critical" count={urgentCount} active={chip === "urgent"} onClick={() => pick("urgent")} />
            <FilterChip label="Overdue" tone="warning" count={overdueCount} active={chip === "overdue"} onClick={() => pick("overdue")} />
          </div>
          <h1 className="dc-form-title">{sentenceCase("Tasks & Escalation")}</h1>
          <div className="dc-form-tools tk-who">
            {ROLE_LABEL[role] || role}: <b>{me}</b>
          </div>
        </div>

        {canManage ? (
          <form
            data-entry-form
            className="field-grid-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (title.trim().length >= 3 && assignee) create.mutate();
            }}
          >
            <label className="gf gf-wide">
              <span className="gf-label">Task</span>
              <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} aria-describedby="tk-title-eg" required minLength={3} />
              <span className="field-example" id="tk-title-eg">For example: CT head without contrast, report to chief</span>
            </label>
            <label className="gf">
              <span className="gf-label">Assign to</span>
              <select className="select" value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                {assignable.length ? null : <option value="">{staffList.isError ? "Staff list unavailable" : "Loading staff..."}</option>}
                {assignable.map((s) => <option key={s.id} value={s.id}>{ROLE_LABEL[s.role] || s.role}: {s.name}</option>)}
              </select>
            </label>
            <label className="gf gf-wide">
              <span className="gf-label">Detail</span>
              <input className="input" value={detail} onChange={(e) => setDetail(e.target.value)} aria-describedby="tk-detail-eg" />
              <span className="field-example" id="tk-detail-eg">Instructions for the assignee</span>
            </label>
            <label className="gf">
              <span className="gf-label">Type</span>
              <select className="select" value={category} onChange={(e) => setCategory(e.target.value)}>
                {CATEGORIES.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
              </select>
            </label>
            <div className="gf">
              <span className="gf-label">Priority</span>
              <div className="dc-radios tk-prio">
                <label className="tk-green"><input type="radio" name="tk-prio" checked={priority === "routine"} onChange={() => setPriority("routine")} /> Normal</label>
                <label className="tk-red"><input type="radio" name="tk-prio" checked={priority === "urgent"} onChange={() => setPriority("urgent")} /> Urgent</label>
                <label className="tk-red"><input type="radio" name="tk-prio" checked={priority === "critical"} onChange={() => setPriority("critical")} /> Critical</label>
              </div>
            </div>
            <label className="gf">
              <span className="gf-label">Due in (hrs)</span>
              <input className="input" type="number" min={1} max={168} value={dueHours} onChange={(e) => setDueHours(Number(e.target.value) || 1)} />
            </label>
            <div className="gf tk-submit">
              <span className="gf-label" />
              <button type="submit" className="btn btn-primary" data-save disabled={busy || title.trim().length < 3 || !assignee}>
                {create.isPending ? "Assigning..." : "Assign task"}
              </button>
            </div>
          </form>
        ) : canWork ? (
          <p className="tk-note">You see the tasks assigned to you as {ROLE_LABEL[role] || role}. Acknowledge, start and complete them here; finished tasks go into the patient chart.</p>
        ) : (
          <p className="tk-note">Read-only view of every task. Senior doctors create and assign tasks; staff work them.</p>
        )}
      </section>

      <p className="page-desc mb-2">Care tasks, who they are given to, when they are due, and how they escalate.</p>
      {error ? <Banner tone="danger" role="alert">{error}</Banner> : null}
      {/* The success toast says this; the banner remains only where there is no toast (the offline preview). */}
      {notice && !error && DEMO_MODE ? <Banner tone="success" role="status">{notice}</Banner> : null}
      {all.length > 0 && openCount === 0 ? <NextStepCta id="tasks" className="mb-3" /> : null}

      <div className="tk-bar">
        <div className="tabs" role="tablist" aria-label="Task view">
          {(["open", "done", "all"] as View[]).map((v) => (
            <button key={v} type="button" role="tab" className="tab" aria-selected={view === v} onClick={() => setView(v)}>
              {v === "open" ? "Task Queue" : v === "done" ? "Completed" : "All Tasks"}
            </button>
          ))}
        </div>
        {seesAll ? (
          <label className="tk-filter">
            SHOW
            <select className="select" value={roleFilter} onChange={(e) => setRoleFilter(e.target.value as typeof roleFilter)}>
              <option value="all">All staff</option>
              <option value="senior_doctor">Senior doctors</option>
              <option value="junior_doctor">Junior doctors</option>
              <option value="nurse">Nurses</option>
            </select>
          </label>
        ) : null}
      </div>

      <div className="dc-tabbody">
        {tasks.isLoading ? <div className="dc-pad"><Skeleton count={5} /></div> : rows.length ? (<>
          <TableToolbar table={table} label="tasks" refresh={{ updatedAt: tasks.dataUpdatedAt, onRefresh: () => void tasks.refetch(), fetching: tasks.isFetching }} />
          <table className="table dc-grid tk-grid sticky-head">
            <thead>
              <tr>
                <th style={{ width: 36 }}>#</th>
                <SortTh table={table} col="priority">Priority</SortTh>
                <SortTh table={table} col="type">Type</SortTh>
                <SortTh table={table} col="task">Task</SortTh>
                <SortTh table={table} col="assigned">Assigned to</SortTh>
                <SortTh table={table} col="due">Due</SortTh>
                <SortTh table={table} col="status">Status</SortTh>
                <th className="right">Action</th>
              </tr>
            </thead>
            <tbody>
              {table.shown.map((t, i) => (
                <Fragment key={t.id}>
                  <tr className={isUrgent(t) && isOpen(t) ? "tk-row-urgent" : ""}>
                    <td>{i + 1}</td>
                    <td><span className={`tk-tag ${isUrgent(t) ? "red" : "green"}`}><span aria-hidden="true">{isUrgent(t) ? "▲ " : "○ "}</span>{t.priority === "critical" ? "CRITICAL" : t.priority === "urgent" ? "URGENT" : "NORMAL"}</span></td>
                    <td className="nowrap">{CATEGORY_LABEL[t.category || "general"] || t.category}</td>
                    <td>
                      <div className="tk-title">{t.title}</div>
                      {t.detail ? <div className="muted small">{t.detail}</div> : null}
                      {t.escalation_level ? (
                        <span className="esc-chip" title={`Escalated (level ${t.escalation_level})${t.escalation_reason ? `: ${t.escalation_reason}` : ""}`}>
                          Escalated {"\u00B7"} level {t.escalation_level}
                          <span className="sr-only">{t.escalation_reason ? `: ${t.escalation_reason}` : ""}</span>
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <div>{t.assigned_to || "-"}</div>
                      <div className="muted small">{ROLE_LABEL[t.assignee_role || ""] || ""}</div>
                    </td>
                    <td className={`nowrap ${t.is_overdue ? "tk-red strong" : ""}`}>{due(t.due_at)}{t.is_overdue ? " (overdue)" : ""}</td>
                    <td className="nowrap"><span className={`tk-status s-${t.status}`}>{STATUS_LABEL[t.status] || t.status}</span></td>
                    <td className="right"><div className="tk-actions">{actions(t)}</div></td>
                  </tr>
                  {reasonFor?.id === t.id ? (
                    <tr className="row-detail">
                      <td colSpan={8}>
                        <ReasonForm
                          mode={reasonFor.mode}
                          busy={busy}
                          onCancel={() => setReasonFor(null)}
                          onConfirm={(reason) => (reasonFor.mode === "escalate" ? escalate : reopen).mutate({ id: t.id, reason })}
                        />
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              ))}
            </tbody>
          </table>
          {!table.shown.length ? <p className="his-box-empty">No tasks match the filter. Use Clear filters to see all {table.total}.</p> : null}
        </>) : (
          <p className="his-box-empty">{chip ? "No tasks match this filter. Click the chip again to clear it." : view === "open" ? "No open tasks in the queue. Tasks appear here when a doctor assigns one or accepts those proposed by a ward round note." : "No tasks to show in this view."} <PageLink page="round" children="Open the ward round" /></p>
        )}
      </div>
    </div>
  );
}
