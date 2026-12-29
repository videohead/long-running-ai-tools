import { z } from "zod";
import { taskStatusPart, type TaskStatus } from "@/lib/task-status";

export const durableReferenceSchema = z.object({
  runId: z.string().uuid(),
  reportId: z.string().uuid(),
  model: z.string().min(1),
});
export type DurableReference = z.infer<typeof durableReferenceSchema>;

const recoveryStateSchema = z.object({
  session_id: z.string(), correlation_id: z.string(), status: z.string(),
  model: z.string().optional(), response: z.string().default(""),
  verdict: z.string().nullable().optional(), error: z.string().nullable().optional(),
  history: z.array(z.string()).default([]),
});

export function recoverDurableState(raw: unknown, chatId: string, reference: DurableReference) {
  const state = recoveryStateSchema.parse(raw);
  if (state.session_id !== chatId || state.correlation_id !== reference.runId) {
    throw new Error("Durable task identity does not match the saved reference.");
  }
  const terminal = ["verified", "partial", "failed", "cancelled", "awaiting_confirmation"].includes(state.status);
  const taskStatus: TaskStatus = state.status === "paused" || state.status === "awaiting_confirmation"
    ? "attention" : ["verified", "partial", "failed", "cancelled"].includes(state.status)
      ? state.status as TaskStatus : "running";
  const prefix = state.status === "verified"
    ? `The durable task completed and MAF verified the evidence (verdict: ${state.verdict ?? "PASS"}).`
    : state.status === "partial"
      ? `The durable task completed without a passing verification (status: partial, verdict: ${state.verdict ?? "PARTIAL"}).`
      : state.status === "failed" ? "The durable task FAILED. Inspect partial effects before continuing."
        : state.status === "cancelled" ? "The durable task was cancelled. Inspect partial effects before continuing." : "Task needs your input.";
  return {
    snapshot: { delegationId: `durable-${reference.runId}`, status: state.status, taskStatus, terminal, history: state.history, message: terminal ? prefix : state.error || `Task ${state.status}` },
    report: terminal ? `${prefix}\n${state.response || state.error || "No final evidence was provided."}` : null,
    model: state.model || reference.model,
  };
}

export function durableReportParts(text: string, model: string) {
  return [
    { type: "text", text },
    taskStatusPart(text),
    { type: "data-model-attribution", data: { model, modelName: model } },
  ];
}