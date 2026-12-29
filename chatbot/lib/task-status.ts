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
  const text = report.trimStart();
  if (
    /^(?:The Agent Framework|The durable) task\b.*(?:report delivery failed|could not deliver the report)/i.test(
      text
    )
  ) {
    return "delivery_failed";
  }
  if (
    /^(?:The Agent Framework|The durable) task\b.*(?:needs|requires) (?:user )?input\b/i.test(
      text
    )
  ) {
    return "attention";
  }
  if (
    text.startsWith("The Agent Framework task was cancelled") ||
    text.startsWith("The durable task was cancelled")
  ) {
    return "cancelled";
  }
  if (
    text.startsWith("The Agent Framework task finished (verdict: FAIL)") ||
    text.startsWith("The Agent Framework task FAILED") ||
    text.startsWith("The durable task FAILED")
  ) {
    return "failed";
  }
  if (
    text.startsWith("The Agent Framework task finished (verdict: PASS)") ||
    text.startsWith("The durable task completed and MAF verified the evidence")
  ) {
    return "verified";
  }
  if (
    text.startsWith("The Agent Framework task finished (verdict: PARTIAL)") ||
    text.startsWith("The durable task completed without a passing verification")
  ) {
    return "partial";
  }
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