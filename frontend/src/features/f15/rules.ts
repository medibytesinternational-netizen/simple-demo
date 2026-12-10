import type { AppTask } from "../../types";
import { MIN_REASON } from "./types";

export function isClosed(task: AppTask): boolean {
  return task.status === "completed" || task.status === "cancelled";
}

/** Only the assignee acknowledges (the server enforces this too). */
export function canAcknowledge(task: AppTask, userName: string | undefined): boolean {
  return !!userName && !!task.assigned_to && task.assigned_to === userName;
}

export function reasonOk(reason: string): boolean {
  return reason.trim().length >= MIN_REASON;
}
