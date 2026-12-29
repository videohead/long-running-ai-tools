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
  if (report.startsWith("The Agent Framework task finished (verdict: PASS)")) return "verified";
  if (report.startsWith("The Agent Framework task finished (verdict: PARTIAL)")) return "partial";
  if (report.startsWith("The Agent Framework task finished (verdict: FAIL)") || report.startsWith("The Agent Framework task FAILED")) return "failed";
  if (report.startsWith("The Agent Framework task was cancelled")) return "cancelled";
  if (report.startsWith("The durable task completed and MAF verified the evidence")) return "verified";
  if (report.startsWith("The durable task completed without a passing verification")) return "partial";
  if (report.startsWith("The durable task FAILED")) return "failed";
  if (report.startsWith("The durable task was cancelled")) return "cancelled";
  return "unknown";
}

export function taskStatusPart(report: string) {
  return { type: "data-task-status" as const, data: { status: taskStatusFromReport(report) } };
}

export function taskStatusFromParts(parts: unknown): TaskStatus | null {
  if (!Array.isArray(parts)) return null;
  for (const part of [...parts].reverse()) {
    if (part?.type === "data-durable-reference") return "unknown";
    if (part?.type === "data-task-status" && isTaskStatus(part.data?.status)) return part.data.status;
    if (part?.type === "tool-delegateToAgentFramework") {
      if (part.state === "output-error") return "unknown";
      return typeof part.output === "string" ? taskStatusFromReport(part.output) : "unknown";
    }
    if (part?.type === "text" && typeof part.text === "string" && part.text.startsWith("The durable task ")) {
      return taskStatusFromReport(part.text);
    }
  }
  return null;
}

export function isTaskStatus(value: unknown): value is TaskStatus {
  return typeof value === "string" && Object.hasOwn(TASK_STATUS_LABELS, value);
}