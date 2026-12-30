import { tool, type UIMessageStreamWriter } from "ai";
import { Agent as UndiciAgent, interceptors } from "undici";
import { z } from "zod";
import { context, propagation } from "@opentelemetry/api";
import { classifyUpstreamErrorMessage } from "@/lib/ai/classify-upstream-error";
import { logger } from "@/lib/logger";
import type { ChatMessage } from "@/lib/types";
import { taskStatusFromReport, type TaskStatus } from "@/lib/task-status";

import { AGENT_FRAMEWORK_URL } from "@/lib/ai/harness-url";

// The harness holds POST /chat open without sending response headers until the
// entire agent run completes (up to MAX_RUN_SECONDS=1800 on the server, see
// agent-framework-service/app.py). Node's default undici headersTimeout
// (~300s) fires before that, aborting the request with HeadersTimeoutError and
// surfacing as a false "harness unavailable" while the run is still
// legitimately in progress. Give the dispatcher a headers and body ceiling
// above the harness budget so long delegations can complete. Keep this above
// MAX_RUN_SECONDS * 1000 if that env var changes.
const HARNESS_RUN_BUDGET_MS = 1_830_000;
const agentFrameworkDispatcher = new UndiciAgent({
  headersTimeout: HARNESS_RUN_BUDGET_MS + 30_000,
  bodyTimeout: HARNESS_RUN_BUDGET_MS + 30_000,
});

// Durable/platform tasks can run for hours with nothing but repeated GET
// polls to report progress. Those polls are idempotent reads, so a single
// transient connection blip (idle keep-alive reset, a momentary restart of
// the harness, a dropped packet) should not blow up the entire delegation --
// but several poll call sites used the bare global `fetch`, and one of them
// (the platform-task poll loop below) had no surrounding try/catch at all,
// so a single failed poll threw past the loop and reported the whole
// multi-hour task as "the harness is down" even though the real backend
// work kept running unattended. Undici ships retry handling for exactly
// this (undici.interceptors.retry / RetryAgent); reuse it instead of
// hand-rolling backoff. Bounded to a handful of fast retries -- this rides
// out a blip, it is not a substitute for the outer poll loop's own interval.
const pollingDispatcher = new UndiciAgent().compose(
  interceptors.retry({
    maxRetries: 3,
    minTimeout: 200,
    maxTimeout: 2000,
    timeoutFactor: 2,
    methods: ["GET"],
    statusCodes: [502, 503, 504],
    errorCodes: [
      "ECONNRESET",
      "ECONNREFUSED",
      "ENOTFOUND",
      "ENETDOWN",
      "ENETUNREACH",
      "EHOSTDOWN",
      "EHOSTUNREACH",
      "UND_ERR_SOCKET",
    ],
  })
);

// How often to poll the harness's /runs/{session_id}/progress endpoint while
// the main /chat request is still in flight. The harness loop can run for
// several minutes with nothing but this polling to report back.
const PROGRESS_POLL_INTERVAL_MS = 6000;

const agentFrameworkResponseSchema = z.object({
  finish_reason: z.string().nullable().optional(),
  model: z.string().optional(),
  pending_tasks: z.array(z.string()).default([]),
  response: z.string().trim().min(1),
  status: z.enum(["completed", "incomplete"]).optional(),
});

// Structured error detail the harness attaches to a 502 when its own run
// fails (see agent-framework-service/app.py's _classify_upstream_error).
// Older/unrebuilt harness instances may still return a plain string detail,
// so every field here is optional and callers must fall back to classifying
// the raw text themselves.
const agentFrameworkErrorDetailSchema = z.object({
  component: z.string().optional(),
  error: z.string().optional(),
  message: z.string().optional(),
  raw: z.string().optional(),
});

const agentFrameworkProgressSchema = z.object({
  active: z.boolean().optional(),
  elapsed_s: z.number(),
  history: z.array(z.string()).default([]),
  iteration: z.number(),
  last_event: z.string(),
  last_tool: z.string().nullable(),
  max_iterations: z.number(),
});

// --- Long-running task schemas (async request-reply pattern) ---

const taskSubmitResponseSchema = z.object({
  task_id: z.string(),
  session_id: z.string(),
  status: z.string(),
  message: z.string().optional(),
});

const taskStatusSchema = z.object({
  task_id: z.string(),
  session_id: z.string(),
  status: z.string(),
  progress_pct: z.number(),
  current_step: z.number(),
  total_steps: z.number(),
  last_event: z.string(),
  history: z.array(z.string()).default([]),
  step_status: z.object({
    current_step: z.number(),
    total_steps: z.number(),
    steps: z.array(z.object({
      step: z.number(),
      title: z.string(),
      status: z.string(),
      duration_s: z.number().nullable().optional(),
    })).default([]),
    completed: z.number(),
    failed: z.number(),
  }).default({ current_step: 0, total_steps: 0, steps: [], completed: 0, failed: 0 }),
  verdict: z.string().nullable().optional(),
  verdict_summary: z.string().nullable().optional(),
  response: z.string().default(""),
  error: z.string().nullable().optional(),
  finish_reason: z.string().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
  started_at: z.string().nullable().optional(),
  finished_at: z.string().nullable().optional(),
  total_duration_s: z.number().nullable().optional(),
  tokens_used: z.number().default(0),
  tokens_budget: z.number().default(0),
  user_interventions: z.array(z.object({
    step: z.number(),
    input: z.string(),
    timestamp: z.string(),
  })).default([]),
  active: z.boolean().default(false),
});

const platformTaskSchema = z.object({
  session_id: z.string(),
  platform_task_id: z.string(),
  correlation_id: z.string(),
  status: z.enum([
    "routing",
    "awaiting_confirmation",
    "admitted",
    "executing",
    "paused",
    "evaluating",
    "verified",
    "partial",
    "failed",
    "cancelled",
  ]),
  gateway_status: z.string(),
  plan: z.array(z.object({
    step: z.number(),
    title: z.string(),
    detail: z.string(),
    tools: z.array(z.string()).default([]),
  })).default([]),
  verdict: z.string().nullable().optional(),
  verdict_summary: z.string().nullable().optional(),
  response: z.string().default(""),
  error: z.string().nullable().optional(),
  // Live sub-step progress mirrored from the underlying task_runner task
  // (see agent-framework-service's PlatformTaskCoordinator). Enrichment only
  // happens once poll() has run at least once against a queued/running
  // gateway status, so a fresh submission response (and some terminal ones)
  // carry PlatformTaskState's literal dataclass default: an EMPTY object
  // `{}`, not an absent/undefined field. Every inner field must therefore
  // have its own `.default()` -- making the outer object `.optional()`
  // alone is not enough, since Zod still validates `{}` against the full
  // inner shape once the key is present. (This was the exact cause of a
  // "schema validation error" on every platform-task delegation attempt.)
  step_status: z.object({
    current_step: z.number().default(0),
    total_steps: z.number().default(0),
    steps: z.array(z.object({
      step: z.number(),
      title: z.string(),
      status: z.string(),
      duration_s: z.number().nullable().optional(),
    })).default([]),
    completed: z.number().default(0),
    failed: z.number().default(0),
  }).optional(),
  progress_pct: z.number().default(0),
  eta_seconds: z.number().nullable().optional(),
  history: z.array(z.string()).default([]),
  // What the run actually did (tool calls per step) plus model usage
  // mirrors. Defaults keep older/unrebuilt harness instances valid.
  tool_activity: z
    .array(
      z.object({
        error: z.boolean().default(false),
        step: z.number(),
        tool: z.string(),
      })
    )
    .default([]),
  // The generator's live narration: streamed text fragments of the running
  // step, so the card can show "thinking out loud" progress (Option A) in
  // addition to the tool-call ticker (Option B). Defaults keep older
  // harness instances valid.
  narration: z.array(z.string()).default([]),
  // Model throughput from LiteLLM (daily-activity + spend-logs), sampled
  // each harness poll while the task runs. Works for local AND remote models
  // (supersedes the basalt-only /status probe). The whole key can be absent
  // or null when LiteLLM is unreachable or has no data for the model -- the
  // card only renders it when a real tokens_per_s is present. `source` is
  // "recent" (spend-logs over the last few minutes), "delta" (daily counters
  // diffed across polls), or "window" (day-to-date aggregate); every inner
  // field is optional/defaulted so older harness instances and partial
  // payloads still parse.
  runner_status: z
    .object({
      tokens_per_s: z.number().nullable().optional(),
      model: z.string().optional(),
      source: z.string().optional(),
    })
    .nullable()
    .optional(),
  token_usage: z.record(z.string(), z.number()).default({}),
  model_calls: z.number().default(0),
});

// How often to poll the task status endpoint while a long-running task is in
// flight. The task runner checkpoints after each plan step, so progress
// updates are available at each step boundary.
const TASK_POLL_INTERVAL_MS = 5000;

function agentFrameworkHeaders(sessionId: string, runId: string) {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Chat-ID": sessionId,
    "X-Run-ID": runId,
  };
  propagation.inject(context.active(), headers);
  return headers;
}

function platformPollIntervalMs() {
  const configured = Number(process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS);
  return Number.isFinite(configured) && configured >= 0
    ? configured
    : TASK_POLL_INTERVAL_MS;
}

// Maximum time to wait for a task to complete before giving up on polling.
// This is much longer than the synchronous /chat budget because tasks can
// run for hours.
const TASK_MAX_WAIT_MS = 12 * 60 * 60 * 1000; // 12 hours

// A single tool call the harness generator made during a plan step.
// Mirrors the harness's tool_activity entries (see agent-framework-service's
// pipeline.extract_tool_activity).
type ToolActivityEntry = {
  error: boolean;
  step: number;
  tool: string;
};

// A single poll result from GET /runs/{session_id}/progress, shaped for
// rendering: a short human-readable summary plus the harness's deduped event
// log so the UI can show a turn-by-turn timeline instead of only the latest
// line (which otherwise looks identical to a hang once nothing new happens
// between polls).
type AgentFrameworkProgressUpdate = {
  elapsedS: number;
  history: string[];
  iteration: number;
  maxIterations: number;
  message: string;
  // What the run actually DID: tool calls grouped per step, model call and
  // token counts. Optional so the direct /chat progress path (which has no
  // equivalent data) can omit it; the card renders the metrics strip only
  // when these are present.
  modelCalls?: number;
  tokensUsed?: number;
  toolActivity?: ToolActivityEntry[];
  // The generator's live narration: streamed text fragments of the running
  // step (Option A). The card renders these as an incrementally-updating
  // transcript instead of a static step title for minutes. Optional: the
  // direct /chat path has no equivalent data.
  narration?: string[];
  // Seconds since the harness last reported a NEW event (as opposed to our
  // own poll tick). The UI uses this to tell "working quietly on step N" from
  // "nothing new for a long time" -- without it a stable snapshot and a hung
  // tool call render identically. Optional: the direct /chat progress path
  // cannot compute it (the harness does not expose a per-event timestamp
  // there), so it stays undefined and the UI only shows the silence hint when
  // a real value is present.
  silentSinceS?: number;
  // Live decode rate from the local model runner (Basalt /status). When the
  // runner is actively generating, the UI shows this instead of (or next
  // to) the silence hint so a slow-but-healthy generation is not mistaken
  // for a stall. Optional: remote models and the direct /chat path have no
  // equivalent rate.
  runnerTokensPerS?: number;
  runnerBusy?: boolean;
};

// A live per-tick heartbeat: elapsed seconds since the delegation started.
// Emitted on EVERY poll regardless of whether the harness reported anything
// new, so the UI's elapsed counter keeps moving and a quiet-but-alive run is
// never visually identical to a dead one.
function heartbeatElapsedS(startedAtMs: number): number {
  return Math.round((Date.now() - startedAtMs) / 1000);
}

// Upper bound for watching someone else's already-running session via the
// 409 "busy" path. Matches agent-framework-service's own MAX_RUN_SECONDS
// default so we never wait meaningfully longer than the harness itself would
// before giving up on a run.
const BUSY_SESSION_WATCH_TIMEOUT_MS = 1_800_000;

function busySessionWatchTimeoutMs() {
  const configured = Number(process.env.CHATBOT_BUSY_SESSION_WATCH_TIMEOUT_MS);
  return Number.isFinite(configured) && configured >= 0
    ? configured
    : BUSY_SESSION_WATCH_TIMEOUT_MS;
}

async function fetchAgentFrameworkProgress(
  sessionId: string
): Promise<(AgentFrameworkProgressUpdate & { active: boolean }) | null> {
  try {
    const response = await fetch(
      `${AGENT_FRAMEWORK_URL}/runs/${sessionId}/progress`,
      {
        signal: AbortSignal.timeout(4000),
        // @ts-expect-error - `dispatcher` is a valid undici fetch option but
        // is not present in the DOM/lib fetch RequestInit type.
        dispatcher: pollingDispatcher,
      }
    );
    if (!response.ok) {
      return null;
    }
    const parsed = agentFrameworkProgressSchema.safeParse(
      await response.json()
    );
    if (!parsed.success) {
      return null;
    }
    const {
      active,
      elapsed_s,
      history,
      iteration,
      last_event,
      last_tool,
      max_iterations,
    } = parsed.data;
    const toolSuffix = last_tool ? ` (${last_tool})` : "";
    return {
      active: active ?? true,
      elapsedS: elapsed_s,
      history,
      iteration,
      maxIterations: max_iterations,
      message: `Agent Framework: ${last_event}${toolSuffix} \u2014 step ${iteration}/${max_iterations}, ${Math.round(elapsed_s)}s elapsed`,
    };
  } catch {
    // Progress polling is best-effort; the main /chat request is the source
    // of truth, so a failed poll just means one fewer status update.
    return null;
  }
}

/**
 * Watch an already-running session's progress until it frees up (or we time
 * out), surfacing the same live updates a normal run would. Without this, a
 * duplicate/concurrent delegation that hits the harness's 409 "busy" response
 * returns one static sentence and then the UI goes completely silent for
 * however long the original run takes — indistinguishable from a hang.
 */
async function watchBusySession(
  sessionId: string,
  onProgress?: (update: AgentFrameworkProgressUpdate) => void
): Promise<"freed" | "timed_out"> {
  const deadline = Date.now() + busySessionWatchTimeoutMs();
  while (Date.now() < deadline) {
    const progress = await fetchAgentFrameworkProgress(sessionId);
    if (progress) {
      onProgress?.(progress);
      if (!progress.active) {
        return "freed";
      }
    }
    await new Promise((resolve) =>
      setTimeout(resolve, PROGRESS_POLL_INTERVAL_MS)
    );
  }
  return "timed_out";
}

// --- Durable-task snapshot (browser-owned progress channel, D1) ---

/**
 * One snapshot of a chat's durable-task state, shaped for browser consumption.
 * This is the payload of both the server-side submit write (D3 fire-and-reply)
 * and GET /api/tasks/progress (D1 re-attach after refresh). Fields are
 * omitted while unknown so the client can tell "no platform task yet" from
 * "platform task registered but pre-first-poll".
 */
export type DurableTaskSnapshot = {
  taskStatus?: TaskStatus;
  delegationId?: string;
  elapsedS?: number;
  history?: string[];
  iteration?: number;
  maxIterations?: number;
  message?: string;
  modelCalls?: number;
  narration?: string[];
  // Live decode rate from the local model runner (Basalt /status): the
  // card shows "generating at N tok/s" while the runner is busy, so a
  // long quiet stretch can be read as healthy generation rather than a
  // hang. Undefined for remote models or unreachable runners.
  runnerTokensPerS?: number;
  runnerBusy?: boolean;
  silentSinceS?: number;
  status?: string;
  taskId?: string;
  terminal?: boolean;
  tokensUsed?: number;
  toolActivity?: ToolActivityEntry[];
};

// The live view's budget. Deliberately much shorter than TASK_MAX_WAIT_MS
// (24h): once this window closes the chatbot stops reporting, but the
// harness task keeps running server-side (D3). Extending it past the route's
// maxDuration (~31 min) is pointless anyway -- the response stream dies there.
const DURABLE_VIEW_BUDGET_MS = 25 * 60 * 1000;

// Process-level registry of durable tasks this chatbot instance owns. The
// D1 progress endpoint reads it so a refreshed page can re-attach to a
// still-running delegation without the browser knowing execution ids; the
// tool's execute() writes into it on registration and completion.
//
// Scope limits (accepted for now, see docs/durable-progress-streaming.md D1):
// the registry is per-process and in-memory. Multiple chatbot replicas or a
// process restart lose entries; the endpoint answers 404 then and the client
// falls back to the last status it received. Full fix is persistence in the
// database, tracked as a follow-up.
const durableTaskRegistry = new Map<
  string,
  {
    chatId: string;
    promise: Promise<string>;
    snapshot: DurableTaskSnapshot;
  }
>();

export function getDurableTaskSnapshot(chatId: string) {
  return durableTaskRegistry.get(chatId)?.snapshot;
}

export function updateDurableProgress(chatId: string, update: Partial<DurableTaskSnapshot>) {
  const entry = durableTaskRegistry.get(chatId);
  if (entry && !entry.snapshot.terminal) entry.snapshot = { ...entry.snapshot, ...update };
}

/**
 * Register a durable task so the browser can re-attach to it via
 * GET /api/tasks/progress even after the originating /api/chat response has
 * closed (refresh, navigation, or the ~31-minute route budget expiring).
 * `chatId` is the durable session identity: durable delegations are keyed by
 * session on the harness side, so a new delegation for the same chat
 * replaces the previous terminal registration.
 *
 * Returns true when this call registered a task (the caller should then
 * stop its own in-stream poll loop -- the browser gets updates from the D1
 * channel instead), false when a task for this chat was already registered
 * (the caller keeps its in-stream loop so the existing card keeps working).
 * Completion follows persistence; terminal snapshots expire after one hour.
 */
export function registerDurableTask(
  chatId: string,
  delegationId: string,
  promise: Promise<string>,
  onSnapshot: (snapshot: DurableTaskSnapshot) => void,
  persistResult?: (text: string) => Promise<unknown>
): boolean {
  if (durableTaskRegistry.has(chatId) && !durableTaskRegistry.get(chatId)?.snapshot.terminal) {
    return false;
  }
  const entry: {
    chatId: string;
    promise: Promise<string>;
    snapshot: DurableTaskSnapshot;
  } = {
    chatId,
    promise,
    snapshot: { delegationId },
  };
  durableTaskRegistry.set(chatId, entry);
  void promise
    .then(async (text) => {
      await persistResult?.(text);
      entry.snapshot = {
        ...entry.snapshot,
        status: "completed",
        taskStatus: taskStatusFromReport(text),
        terminal: true,
        message: "Task report is ready.",
      };
    })
    .catch(() => {
      entry.snapshot = {
        ...entry.snapshot,
        status: "failed",
        taskStatus: "delivery_failed",
        terminal: true,
        message: "Task report delivery failed. Check the existing task before retrying work.",
      };
    })
    .finally(() => {
      const cleanup = setTimeout(() => {
        if (durableTaskRegistry.get(chatId) === entry) {
          durableTaskRegistry.delete(chatId);
        }
      }, 60 * 60 * 1000);
      cleanup.unref();
    });
  entry.snapshot = {
    ...entry.snapshot,
    message:
      "Durable task registered -- this card stays live across refreshes; the chat reply follows when the task finishes.",
    status: "submitted",
    taskStatus: "running",
  };
  onSnapshot(entry.snapshot);
  return true;
}

/**
 * Feed live metrics into a registered durable task's snapshot so the D1
 * progress endpoint serves them to re-attached browsers. No-op when the chat
 * has no registration (the in-stream card still gets the metrics directly).
 */
export function recordDurableTaskMetrics(
  chatId: string,
  metrics: {
    modelCalls?: number;
    narration?: string[];
    runnerBusy?: boolean;
    runnerTokensPerS?: number;
    tokensUsed?: number;
    toolActivity?: ToolActivityEntry[];
  }
) {
  const entry = durableTaskRegistry.get(chatId);
  if (!entry) {
    return;
  }
  entry.snapshot = {
    ...entry.snapshot,
    modelCalls: metrics.modelCalls,
    narration: metrics.narration,
    runnerBusy: metrics.runnerBusy,
    runnerTokensPerS: metrics.runnerTokensPerS,
    tokensUsed: metrics.tokensUsed,
    toolActivity: metrics.toolActivity,
  };
}

// --- Long-running task functions (async request-reply pattern) ---

/**
 * Submit a long-running task to the agent framework. Returns immediately
 * with a task_id (202 Accepted). The task executes in the background.
 */
async function submitAgentFrameworkTask(
  request: string,
  sessionId: string,
  modelId: string | undefined,
  runId: string,
  subjectId?: string
): Promise<{ taskId: string; sessionId: string; status: string } | null> {
  try {
    const body: Record<string, string> = {
      message: request,
      session_id: sessionId,
      run_id: runId,
    };
    if (modelId) {
      body.model = modelId;
    }
    if (subjectId) {
      body.subject_id = subjectId;
      body.chat_id = sessionId;
    }

    const response = await fetch(`${AGENT_FRAMEWORK_URL}/tasks`, {
      body: JSON.stringify(body),
      headers: agentFrameworkHeaders(sessionId, runId),
      method: "POST",
      signal: AbortSignal.timeout(10_000), // Short timeout: should return 202 quickly
    });

    if (!response.ok) {
      logger.error("agent_framework.task.submit_failed", {
        httpStatus: response.status,
        runId,
        sessionId,
      });
      return null;
    }

    const parsed = taskSubmitResponseSchema.safeParse(await response.json());
    if (!parsed.success) {
      logger.error("agent_framework.task.submit_parse_failed", {
        runId,
        sessionId,
      });
      return null;
    }

    logger.info("agent_framework.task.submitted", {
      taskId: parsed.data.task_id,
      runId,
      sessionId,
    });
    return {
      taskId: parsed.data.task_id,
      sessionId: parsed.data.session_id,
      status: parsed.data.status,
    };
  } catch (error) {
    logger.error("agent_framework.task.submit_error", {
      error,
      runId,
      sessionId,
    });
    return null;
  }
}

/**
 * Poll the status of a long-running task. Returns the task status or null
 * if the task is not found.
 */
async function fetchAgentFrameworkTaskStatus(
  sessionId: string
): Promise<{
  status: string;
  progressPct: number;
  currentStep: number;
  totalSteps: number;
  lastEvent: string;
  history: string[];
  response: string;
  verdict: string | null;
  error: string | null;
  active: boolean;
} | null> {
  try {
    const response = await fetch(
      `${AGENT_FRAMEWORK_URL}/tasks/session/${sessionId}`,
      {
        signal: AbortSignal.timeout(5000),
        // @ts-expect-error - `dispatcher` is a valid undici fetch option but
        // is not present in the DOM/lib fetch RequestInit type.
        dispatcher: pollingDispatcher,
      }
    );
    if (!response.ok) {
      return null;
    }
    const parsed = taskStatusSchema.safeParse(await response.json());
    if (!parsed.success) {
      return null;
    }
    const t = parsed.data;
    return {
      status: t.status,
      progressPct: t.progress_pct,
      currentStep: t.current_step,
      totalSteps: t.total_steps,
      lastEvent: t.last_event,
      history: t.history,
      response: t.response,
      verdict: t.verdict ?? null,
      error: t.error ?? null,
      active: t.active,
    };
  } catch {
    return null;
  }
}

/**
 * Poll a long-running task until it completes, fails, or times out.
 * Surfaces progress updates via the onProgress callback.
 */
async function pollAgentFrameworkTask(
  sessionId: string,
  startedAt: number,
  onProgress?: (update: AgentFrameworkProgressUpdate) => void
): Promise<{
  outcome: "completed" | "failed" | "cancelled" | "timed_out";
  response: string;
  verdict: string | null;
  error: string | null;
}> {
  const deadline = Date.now() + TASK_MAX_WAIT_MS;
  let lastStatus = "";
  // Anchor for "how long since the harness said anything NEW". Emitted as
  // silentSinceS so the UI can distinguish a quiet-but-advancing run from a
  // hung tool call instead of rendering both as the same frozen line.
  let lastChangeAtMs = Date.now();
  let lastSignature = "";

  while (Date.now() < deadline) {
    const taskStatus = await fetchAgentFrameworkTaskStatus(sessionId);
    if (taskStatus) {
      // Emit progress update
      if (onProgress) {
        const stepInfo = taskStatus.totalSteps > 0
          ? `step ${taskStatus.currentStep}/${taskStatus.totalSteps}`
          : "planning";
        const elapsedS = heartbeatElapsedS(startedAt);
        const signature = `${taskStatus.status}|${taskStatus.lastEvent}|${taskStatus.currentStep}|${taskStatus.history.at(-1) ?? ""}`;
        if (signature !== lastSignature) {
          lastSignature = signature;
          lastChangeAtMs = Date.now();
        }
        onProgress({
          elapsedS,
          history: taskStatus.history,
          iteration: taskStatus.currentStep,
          maxIterations: taskStatus.totalSteps,
          message: taskStatus.status === "paused"
            ? `Paused for your input: ${taskStatus.error ?? taskStatus.lastEvent}`
            : `Agent Framework task: ${taskStatus.lastEvent} \u2014 ${stepInfo}, ${taskStatus.progressPct}%`,
          silentSinceS: Math.round((Date.now() - lastChangeAtMs) / 1000),
        });
      }

      // Check for terminal states
      if (taskStatus.status === "completed") {
        return {
          outcome: "completed",
          response: taskStatus.response,
          verdict: taskStatus.verdict,
          error: null,
        };
      }
      if (taskStatus.status === "failed") {
        return {
          outcome: "failed",
          response: taskStatus.response,
          verdict: taskStatus.verdict,
          error: taskStatus.error,
        };
      }
      if (taskStatus.status === "cancelled") {
        return {
          outcome: "cancelled",
          response: taskStatus.response,
          verdict: null,
          error: "Task was cancelled.",
        };
      }

      // Track status changes for logging
      if (taskStatus.status !== lastStatus) {
        logger.info("agent_framework.task.status_changed", {
          from: lastStatus || "none",
          to: taskStatus.status,
          progressPct: taskStatus.progressPct,
          sessionId,
        });
        lastStatus = taskStatus.status;
      }
    }

    await new Promise((resolve) =>
      setTimeout(resolve, TASK_POLL_INTERVAL_MS)
    );
  }

  return {
    outcome: "timed_out",
    response: "",
    verdict: null,
    error: `Task polling timed out after ${TASK_MAX_WAIT_MS / 3600000} hours.`,
  };
}

/**
 * Submit a long-running task and poll until completion. This is the async
 * alternative to callAgentFramework for tasks that may run for hours or days.
 */
export async function callAgentFrameworkTask(
  request: string,
  sessionId: string,
  modelId: string | undefined,
  runId: string,
  onProgress?: (update: AgentFrameworkProgressUpdate) => void,
  subjectId?: string
): Promise<string> {
  const startedAt = Date.now();
  logger.info("agent_framework.task.start", { modelId, runId, sessionId });

  // Emit immediate acknowledgement
  onProgress?.({
    elapsedS: 0,
    history: [],
    iteration: 0,
    maxIterations: 0,
    message: "Agent Framework: submitting long-running task...",
    silentSinceS: 0,
  });

  // Submit the task
  const submitted = await submitAgentFrameworkTask(request, sessionId, modelId, runId, subjectId);
  if (!submitted) {
    // Fall back to synchronous /chat if task submission fails
    logger.warn("agent_framework.task.fallback_to_chat", { runId, sessionId });
    return callAgentFramework(request, sessionId, modelId, runId, onProgress);
  }

  onProgress?.({
    elapsedS: heartbeatElapsedS(startedAt),
    history: [],
    iteration: 0,
    maxIterations: 0,
    message: `Agent Framework: task ${submitted.taskId} accepted, executing in background...`,
    silentSinceS: 0,
  });

  // Poll until completion
  const result = await pollAgentFrameworkTask(sessionId, startedAt, onProgress);

  const durationMs = Date.now() - startedAt;
  logger.info("agent_framework.task.result", {
    durationMs,
    outcome: result.outcome,
    runId,
    sessionId,
    taskId: submitted.taskId,
  });

  if (result.outcome === "completed") {
    const verdictNote = result.verdict
      ? ` (verdict: ${result.verdict})`
      : "";
    return `The Agent Framework task finished${verdictNote}. Report only changes and validation evidenced by its final report.\nTask report:\n${result.response}`;
  }

  if (result.outcome === "failed") {
    // Keep the human in the loop: report the failure (including a step
    // timeout) to the user verbatim so they can decide whether to abort,
    // narrow the scope, or continue. Do not silently retry the same scope.
    const detail = result.error ?? "unknown error";
    return `The Agent Framework task FAILED. Report this to the user verbatim so they can decide whether to abort, narrow the scope, or continue -- do NOT retry the same request unchanged. Host changes may already have been applied.\nDetail:\n${detail}${result.response ? `\nPartial report:\n${result.response}` : ""}`;
  }

  if (result.outcome === "cancelled") {
    return "The Agent Framework task was cancelled. No further work was done.";
  }

  // Timed out
  return `The Agent Framework task is still running after ${TASK_MAX_WAIT_MS / 3600000} hours of polling. The task may still complete in the background. Check back later or re-poll the task status.`;
}

export async function callAgentFrameworkPlatformTask(
  request: string,
  sessionId: string,
  subjectId: string,
  runId: string,
  modelId?: string,
  onProgress?: (update: AgentFrameworkProgressUpdate) => void
): Promise<string> {
  const submitResponse = await fetch(`${AGENT_FRAMEWORK_URL}/platform/tasks`, {
    body: JSON.stringify({
      message: request,
      run_id: runId,
      session_id: sessionId,
      subject_id: subjectId,
      ...(modelId ? { model: modelId } : {}),
    }),
    headers: agentFrameworkHeaders(sessionId, runId),
    method: "POST",
    signal: AbortSignal.timeout(180_000),
  });
  if (!submitResponse.ok) {
    const responseText = (await submitResponse.text()).trim().slice(0, 1000);
    throw new Error(
      `Platform task submission failed with HTTP ${submitResponse.status}${
        responseText ? `: ${responseText}` : ""
      }`
    );
  }
  let state = platformTaskSchema.parse(await submitResponse.json());
  const startedAt = Date.now();
  const deadline = startedAt + TASK_MAX_WAIT_MS;
  // A single transient poll failure must not end a delegation that may have
  // hours of real backend progress behind it -- the retry dispatcher below
  // rides out quick blips, but something longer-lived (a restart, a
  // sustained network partition) still needs a bound so this doesn't spin
  // silently forever. MAX_CONSECUTIVE_POLL_FAILURES caps that at roughly
  // (cap * poll interval) of continuous failures before giving up.
  const MAX_CONSECUTIVE_POLL_FAILURES = 20;
  let consecutivePollFailures = 0;
  // See pollAgentFrameworkTask: track when the durable task last reported
  // anything genuinely new so the card can show "no new output for 4m" rather
  // than a frozen line indistinguishable from a hang.
  let lastChangeAtMs = Date.now();
  let lastSignature = "";
  while (Date.now() < deadline) {
    // Emit a progress update on every poll tick, not only when the
    // coarse admitted/executing/evaluating status string changes. The
    // underlying durable work can run for many minutes within a single
    // "executing" status, and only updating on status change left the UI
    // showing a static "0s elapsed" line for the whole run, indistinguishable
    // from a hang. Real sub-steps (when the harness reports step_status) and
    // a rough time estimate are included so the user knows what is actually
    // happening and roughly how much longer to expect.
    if (state.status === "awaiting_confirmation") {
      return state.response || "Please clarify the task scope before execution can begin.";
    }
    const registryEntry = durableTaskRegistry.get(sessionId);
    if (registryEntry) {
      registryEntry.snapshot.taskStatus = state.status === "paused" ? "attention" : "running";
    }
    const steps = state.step_status?.steps ?? [];
    const stepLines = steps.length
      ? steps.map((step) => `${step.step}. ${step.title} (${step.status})`)
      : state.plan.map((step) => `${step.step}. ${step.title}`);
    const etaMinutes =
      typeof state.eta_seconds === "number" && state.eta_seconds > 0
        ? Math.max(1, Math.round(state.eta_seconds / 60))
        : null;
    const etaSuffix = etaMinutes
      ? ` \u2014 about ${etaMinutes}m remaining, check back soon`
      : "";
    // Include the tool-activity tail in the silence signature: a run whose
    // step title is unchanged but which is actively making tool calls is NOT
    // silent, and labeling it "no new output" would be wrong.
    const activityTail = state.tool_activity.at(-1);
    // Keep the human in the loop live: if the harness has reported a step
    // failure/timeout in its event history (e.g. "step 1 failed: ... TIMEOUT
    // ..."), surface it on the card IMMEDIATELY -- while the delegation is
    // still polling -- instead of only when the whole run settles. A user
    // watching a silent card for 10 minutes with no signal that step 1
    // already timed out cannot abort in time.
    const failureEvent = [...state.history]
      .reverse()
      .find((event) => /failed|TIMEOUT|stalled|Intervention required/i.test(event));
    // Narration (streamed thinking fragments) counts as activity too: a run
    // that is narrating is NOT silent even if the step title is unchanged.
    const narrationTail = state.narration.at(-1) ?? "";
    const signature = `${state.status}|${state.gateway_status}|${state.step_status?.current_step ?? 0}|${stepLines.join("|")}|${state.tool_activity.length}|${activityTail?.tool ?? ""}|${activityTail?.error ?? ""}|${failureEvent ?? ""}|${state.narration.length}|${narrationTail}`;
    if (signature !== lastSignature) {
      lastSignature = signature;
      lastChangeAtMs = Date.now();
    }
    const baseMessage = `Switching effort to a durable task: ${state.status} (status: ${state.gateway_status})${etaSuffix}`;
    const message = state.status === "paused"
      ? `Paused for your input: ${state.error ?? failureEvent ?? "Confirm the project or provide a correction."}`
      : failureEvent
      ? `${baseMessage} — ⚠ ${failureEvent.replace(/^\[\d+s\]\s*/, "")}`
      : baseMessage;
    onProgress?.({
      elapsedS: (Date.now() - startedAt) / 1000,
      history: failureEvent ? [...stepLines, failureEvent] : stepLines,
      iteration: state.step_status?.current_step ?? (state.status === "evaluating" ? 2 : 1),
      maxIterations: state.step_status?.total_steps || 2,
      message,
      modelCalls: state.model_calls,
      narration: state.narration,
      // Live model throughput (LiteLLM): the card uses this to distinguish
      // "the model is generating (slowly) right now" from "nothing has
      // happened for a while" during long single steps. Any positive rate
      // counts as active generation.
      runnerTokensPerS:
        typeof state.runner_status?.tokens_per_s === "number" &&
        state.runner_status.tokens_per_s > 0
          ? state.runner_status.tokens_per_s
          : undefined,
      runnerBusy:
        typeof state.runner_status?.tokens_per_s === "number" &&
        state.runner_status.tokens_per_s > 0,
      silentSinceS: Math.round((Date.now() - lastChangeAtMs) / 1000),
      tokensUsed: state.token_usage.total_token_count ?? 0,
      toolActivity: state.tool_activity,
    });
    if (["verified", "partial", "failed", "cancelled"].includes(state.status)) {
      if (state.status === "cancelled") {
        // User-requested abort (the card's stop control) or a supervising
        // workflow cancel: report it as cancelled, not failed -- the work
        // stopped on purpose, and host changes made before the abort may
        // already be applied.
        return `The durable task was cancelled at the user's request (last status: ${state.gateway_status}). Work may already have been applied to the host before the cancel; check the session before retrying. Partial report:\n${state.response || state.error || "No partial report was produced."}`;
      }
      if (state.status === "verified") {
        return `The durable task completed and MAF verified the evidence (verdict: ${state.verdict ?? "PASS"}).\n${state.response}`;
      }
      if (state.status === "failed") {
        // Keep the human in the loop: a failed durable task (including a
        // step timeout) must be reported to the user VERBATIM so they can
        // decide whether to abort, narrow the scope, or continue. Do not
        // silently retry the same scope -- a timeout will time out the same
        // way (observed live: two consecutive 600s timeouts on identical
        // scope before the user was told).
        const detail = state.error || state.response || "No error detail was reported.";
        return `The durable task FAILED. Report this to the user verbatim so they can decide whether to abort, narrow the scope, or continue -- do NOT retry the same request unchanged:\n${detail}`;
      }
      return `The durable task completed without a passing verification (status: ${state.status}, verdict: ${state.verdict ?? "not reported"}).\n${state.response || state.error || "No verified result was produced."}`;
    }
    await new Promise((resolve) => setTimeout(resolve, platformPollIntervalMs()));
    // This fetch previously had NO try/catch: a single reset connection
    // during a multi-hour poll loop threw past the entire function and
    // reported "the harness is down" even though the durable task was still
    // running server-side unattended. Retries (pollingDispatcher) absorb a
    // quick blip; a bounded failure streak below absorbs anything longer
    // without either hanging forever or losing a real outage silently.
    let pollResponse: Response;
    try {
      pollResponse = await fetch(
        `${AGENT_FRAMEWORK_URL}/platform/tasks/${encodeURIComponent(sessionId)}?subject_id=${encodeURIComponent(subjectId)}`,
        {
          signal: AbortSignal.timeout(180_000),
          // @ts-expect-error - `dispatcher` is a valid undici fetch option
          // but is not present in the DOM/lib fetch RequestInit type.
          dispatcher: pollingDispatcher,
        }
      );
    } catch (error) {
      consecutivePollFailures += 1;
      logger.warn("agent_framework.platform.poll_network_error", {
        consecutivePollFailures,
        error,
        sessionId,
      });
      if (consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
        return `Lost contact with the Agent Framework harness while polling a durable task (${consecutivePollFailures} consecutive failed polls). The task may still be running server-side; its session is persisted and can be re-checked later. No new work was started for this request.`;
      }
      if (consecutivePollFailures === 2) {
        onProgress?.({
          elapsedS: (Date.now() - startedAt) / 1000,
          history: stepLines,
          iteration: state.step_status?.current_step ?? 1,
          maxIterations: state.step_status?.total_steps || 2,
          message: `Durable task: ${state.status} \u2014 having trouble reaching the harness to check progress, retrying...`,
        });
      }
      continue;
    }
    if (!pollResponse.ok) {
      consecutivePollFailures += 1;
      logger.warn("agent_framework.platform.poll_bad_status", {
        consecutivePollFailures,
        httpStatus: pollResponse.status,
        sessionId,
      });
      if (consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
        return `The Agent Framework harness returned repeated errors (HTTP ${pollResponse.status}) while polling a durable task. The task may still be running server-side; its session is persisted and can be re-checked later. No new work was started for this request.`;
      }
      continue;
    }
    const parsed = platformTaskSchema.safeParse(await pollResponse.json());
    if (!parsed.success) {
      consecutivePollFailures += 1;
      logger.warn("agent_framework.platform.poll_parse_error", {
        consecutivePollFailures,
        sessionId,
        issues: parsed.error.issues.map((issue) => ({ code: issue.code, path: issue.path })),
      });
      if (consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
        return "The Agent Framework harness returned repeatedly malformed responses while polling a durable task. The task may still be running server-side; its session is persisted and can be re-checked later. No new work was started for this request.";
      }
      continue;
    }
    consecutivePollFailures = 0;
    state = parsed.data;
  }
  return "The durable task is still running after the polling window. Its session remains persisted and can be checked later.";
}

export async function callAgentFramework(
  request: string,
  sessionId: string,
  modelId: string | undefined = undefined,
  runId: string = "",
  onProgress?: (update: AgentFrameworkProgressUpdate) => void
) {
  const startedAt = Date.now();
  logger.info("agent_framework.delegate.start", { modelId, runId, sessionId });

  // Emit immediately so the user sees an acknowledgement the moment the
  // delegation starts; the recurring interval alone left a 6-10s silent gap
  // before the first progress poll fired.
  onProgress?.({
    elapsedS: 0,
    history: [],
    iteration: 0,
    maxIterations: 0,
    message: "Agent Framework: delegation started...",
  });
  const pollProgress = () => {
    fetchAgentFrameworkProgress(sessionId).then((progress) => {
      if (progress) {
        onProgress?.(progress);
      }
    });
  };
  const initialPollTimer = onProgress
    ? setTimeout(pollProgress, 500)
    : undefined;
  const pollTimer = onProgress
    ? setInterval(pollProgress, PROGRESS_POLL_INTERVAL_MS)
    : undefined;

  try {
    const body: Record<string, string> = {
      message: request,
      session_id: sessionId,
    };
    if (runId) {
      body.run_id = runId;
    }
    if (modelId) {
      body.model = modelId;
    }

    const response = await fetch(`${AGENT_FRAMEWORK_URL}/chat`, {
      body: JSON.stringify(body),
      headers: agentFrameworkHeaders(sessionId, runId),
      method: "POST",
      signal: AbortSignal.timeout(HARNESS_RUN_BUDGET_MS),
      // @ts-expect-error - `dispatcher` is a valid undici fetch option but is
      // not present in the DOM/lib fetch RequestInit type.
      dispatcher: agentFrameworkDispatcher,
    });
    const bodyResult: unknown = await response.json();
    if (!response.ok) {
      const parsed = z
        .object({ detail: z.unknown().optional() })
        .safeParse(bodyResult);
      const detail = parsed.success ? parsed.data.detail : undefined;
      if (response.status === 409) {
        logger.warn("agent_framework.delegate.busy", { runId, sessionId });
        onProgress?.({
          elapsedS: 0,
          history: [],
          iteration: 0,
          maxIterations: 0,
          message:
            "Agent Framework: waiting for this conversation's already-running delegation to finish...",
        });
        const outcome = await watchBusySession(sessionId, onProgress);
        logger.info("agent_framework.delegate.busy_watch_done", {
          outcome,
          runId,
          sessionId,
        });
        return outcome === "freed"
          ? "The previously active Agent Framework run for this conversation has now finished. No new work was started for this request. Relay that its result should already be visible above; if this request still needs doing, say so and it will be sent as a new delegation."
          : "The previously active Agent Framework run for this conversation has not finished within the wait window. No new work was started for this request. Do not claim the service or filesystem is unavailable; the original run may still complete separately.";
      }
      // Prefer the harness's own classification (it has the real exception
      // object and knows which component failed) over re-parsing a
      // stringified blob here. Fall back to classifying the raw text for
      // harness versions that still return a plain string detail.
      const detailInfo = agentFrameworkErrorDetailSchema.safeParse(detail);
      const classifiedMessage =
        detailInfo.success && detailInfo.data.message
          ? `${detailInfo.data.message}${
              detailInfo.data.component
                ? ` (failure layer: ${detailInfo.data.component})`
                : ""
            }`
          : classifyUpstreamErrorMessage(
              typeof detail === "string"
                ? detail
                : JSON.stringify(detail ?? "no error detail")
            );
      logger.error("agent_framework.delegate.upstream_error", {
        component: detailInfo.success ? detailInfo.data.component : undefined,
        httpStatus: response.status,
        raw: detailInfo.success ? detailInfo.data.raw : detail,
        runId,
        sessionId,
      });
      throw new Error(
        `Agent Framework returned HTTP ${response.status}: ${classifiedMessage}`
      );
    }
    const result = agentFrameworkResponseSchema.parse(bodyResult);

    const completed =
      result.status === "completed" &&
      result.pending_tasks.length === 0 &&
      result.finish_reason === "stop";
    const log = completed ? logger.info : logger.warn;
    log("agent_framework.delegate.result", {
      durationMs: Date.now() - startedAt,
      finishReason: result.finish_reason,
      model: result.model,
      pendingTaskCount: result.pending_tasks.length,
      runId,
      sessionId,
      status: completed ? "completed" : "incomplete",
    });
    if (!completed) {
      const pending = result.pending_tasks.length
        ? `\nRemaining tasks:\n${result.pending_tasks.map((task) => `- ${task}`).join("\n")}`
        : "";
      return `The Agent Framework run is incomplete or its completion is unverified (finish reason: ${result.finish_reason ?? "not reported"}). Host changes may already have been applied. This is not proof of a filesystem outage. Do not claim the requested work is complete, do not create a substitute artifact, and do not retry the same delegation blindly. Relay the harness status report below to the user verbatim, then add one sentence offering to continue the work (a follow-up delegation resumes the same harness session and its remaining tasks).${pending}\nHarness status report:\n${result.response}`;
    }
    return `The Agent Framework run finished. Report only changes and validation evidenced by its final report; do not infer that unmentioned work was completed or create a substitute artifact.\nHarness report:\n${result.response}`;
  } catch (error) {
    logger.error("agent_framework.delegate.error", {
      durationMs: Date.now() - startedAt,
      error,
      runId,
      sessionId,
    });
    if (error instanceof Error && error.name === "TimeoutError") {
      return "The Agent Framework request timed out. Host changes may already have been applied. Check the session and project before retrying; do not claim the work is complete.";
    }
    if (error instanceof z.ZodError) {
      return "The Agent Framework returned an invalid response. The request is not verified as complete; check service logs before retrying.";
    }
    return error instanceof Error &&
      error.message.startsWith("Agent Framework returned HTTP")
      ? `${error.message.slice(0, 500)}. The request failed; host changes may already have been applied. Check the session before retrying.`
      : "The Agent Framework harness is currently unavailable. Please check that the agent-framework-mcp service is running and accessible. See service logs for details.";
  } finally {
    if (initialPollTimer) {
      clearTimeout(initialPollTimer);
    }
    if (pollTimer) {
      clearInterval(pollTimer);
    }
  }
}

export function createAgentFrameworkTool(
  sessionId: string,
  modelId: string | undefined = undefined,
  progress?: {
    dataStream: UIMessageStreamWriter<ChatMessage>;
    modelName: string;
    runId?: string;
  },
  platform?: {
    subjectId: string;
  },
  originalRequest?: string,
  subjectId?: string,
) {
  const executions = new Map<string, Promise<string>>();
  let executionTail: Promise<void> = Promise.resolve();
  return tool({
    description:
      "Delegate host project implementation, complex model-broker, MCP, stack-diagnostics, research, or multiagent work to the Microsoft Agent Framework harness. It can read, edit, browse the web, and validate host projects. Supports long-running multi-step tasks with checkpointing and user intervention. Use direct tools for simple single operations.",
    execute: ({ request }, { toolCallId }) => {
      const requestKey = request.trim();
      const existing = executions.get(requestKey);
      if (existing) {
        logger.warn("agent_framework.delegate.duplicate", { sessionId });
        return existing;
      }
      const onProgress = progress
        ? (update: AgentFrameworkProgressUpdate) => {
            // Also merge metrics into the D1 registry snapshot so a
            // re-attached browser (refreshed page) gets the same live
            // metrics the in-stream card shows.
            recordDurableTaskMetrics(sessionId, {
              modelCalls: update.modelCalls,
              narration: update.narration,
              runnerBusy: update.runnerBusy,
              runnerTokensPerS: update.runnerTokensPerS,
              tokensUsed: update.tokensUsed,
              toolActivity: update.toolActivity,
            });
            progress.dataStream.write({
              data: {
                delegationId: toolCallId,
                elapsedS: update.elapsedS,
                history: update.history,
                iteration: update.iteration,
                maxIterations: update.maxIterations,
                message: update.message,
                modelCalls: update.modelCalls,
                modelId: modelId ?? "",
                modelName: progress.modelName,
                narration: update.narration,
                phase: "thinking",
                runnerBusy: update.runnerBusy,
                runnerTokensPerS: update.runnerTokensPerS,
                silentSinceS: update.silentSinceS,
                tokensUsed: update.tokensUsed,
                toolActivity: update.toolActivity,
              },
              transient: true,
              type: "data-waiting-status",
            });
          }
        : undefined;
      // Use the async task pattern: submit to /tasks (202), then poll
      // /tasks/session/{id} until completion. Falls back to synchronous
      // /chat if task submission fails.
      const projectTags = [...new Set(
        originalRequest?.match(/(?<![\w/])@[a-zA-Z][a-zA-Z0-9_-]*/g) ?? []
      )];
      const delegatedRequest = projectTags.length
        ? `Original user project references: ${projectTags.join(", ")}. These refer to projects under /opt/dev-projects. Resolve them using the registered project profiles and use the canonical root. Do not substitute /opt/<name> or recursively search all of /opt. If a tag is unknown, inspect only /opt/dev-projects or ask for clarification. This project context takes precedence over guessed paths in the delegated request.\n\nDelegated request:\n${request}`
        : request;
      const delegationNumber = executions.size + 1;
      const baseRunId = progress?.runId || crypto.randomUUID();
      const delegationRunId =
        delegationNumber === 1
          ? baseRunId
          : `${baseRunId}-delegation-${delegationNumber}`;
      const execution = executionTail.then(async () => {
        const task = platform
          ? callAgentFrameworkPlatformTask(
              delegatedRequest,
              sessionId,
              platform.subjectId,
              delegationRunId,
              modelId,
              onProgress
            )
          : callAgentFrameworkTask(
              delegatedRequest,
              sessionId,
              modelId,
              delegationRunId,
              onProgress,
              subjectId
            );
        // D1/D3: register the currently-running delegation in the process
        // registry. Registration happens at launch time because distinct
        // requests in one model turn are serialized, not executed in parallel.
        if (progress) {
          registerDurableTask(sessionId, toolCallId, task, () => {});
        }
        return task;
      });
      executions.set(requestKey, execution);
      executionTail = execution.then(
        () => undefined,
        () => undefined
      );
      return execution;
    },
    inputSchema: z.object({
      request: z
        .string()
        .min(1)
        .describe(
          "A complete, self-contained request for the multiagent harness."
        ),
    }),
  });
}
