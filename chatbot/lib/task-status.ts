export type TaskStatus = "running" | "verified" | "partial" | "failed" | "cancelled" | "attention" | "unknown" | "delivery_failed";

export const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  running: "Task running",
  verified: "Task verified",
  partial: "Partially verified",
  failed: "Task failed",
  cancelled: "Task cancelled",
  attention: "Needs input",
  unknown: "Task outcome unknown",
  delivery_failed: "Report delivery failed",
};

export function taskStatusFromReport(report: string): TaskStatus {
  if (report.startsWith("The durable task completed and MAF verified the evidence")) return "verified";
  if (report.startsWith("The durable task completed without a passing verification")) return "partial";
  if (report.startsWith("The durable task FAILED")) return "failed";
  if (report.startsWith("The durable task was cancelled")) return "cancelled";
  return "unknown";
}

export function taskStatusPart(report: string) {
  return { type: "data-task-status", data: { status: taskStatusFromReport(report) } };
}

export function isTaskStatus(value: unknown): value is TaskStatus {
  return typeof value === "string" && Object.hasOwn(TASK_STATUS_LABELS, value);
}