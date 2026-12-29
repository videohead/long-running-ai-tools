"use client";
import type { UseChatHelpers } from "@ai-sdk/react";
import type { DynamicToolUIPart } from "ai";
import {
  ActivityIcon,
  CheckCircleIcon,
  CircleDashedIcon,
  ClockIcon,
  OctagonXIcon,
  PlayIcon,
  WrenchIcon,
  XCircleIcon,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { presentAgentFrameworkOutput } from "@/lib/ai/agent-framework-presentation";
import type { Vote } from "@/lib/db/schema";
import type { ChatMessage } from "@/lib/types";
import { cn, sanitizeText } from "@/lib/utils";
import { MessageContent, MessageResponse } from "../ai-elements/message";
import { Shimmer } from "../ai-elements/shimmer";
import {
  Tool,
  ToolContent,
  ToolHeader,
  ToolInput,
  ToolOutput,
} from "../ai-elements/tool";
import { useDataStream } from "./data-stream-provider";
import {
  buildStreamCards,
  DelegationStreamCards,
} from "./delegation-stream-cards";
import { DocumentToolResult } from "./document";
import { DocumentPreview } from "./document-preview";
import { SparklesIcon } from "./icons";
import { MessageActions } from "./message-actions";
import { MessageReasoning } from "./message-reasoning";
import { PreviewAttachment } from "./preview-attachment";
import { Weather } from "./weather";

function VerificationResult({ verdict, verification }: { verdict?: string; verification?: string }) {
  if (!verdict && !verification) return null;
  return (
    <section className={cn("my-2 border-l-2 pl-3", verdict === "PASS" ? "border-emerald-600" : verdict === "FAIL" ? "border-red-600" : "border-amber-600")} data-testid="task-verification">
      <strong>Verification: {verdict ?? "Not established"}</strong>
      {verification ? <p className="mt-1 whitespace-pre-wrap break-words text-foreground">{verification.replace(/^## Verification:[^\n]*\n?/, "")}</p> : null}
    </section>
  );
}

function MessageTimestamp({ createdAt }: { createdAt?: string }) {
  const [label, setLabel] = useState("");

  useEffect(() => {
    const date = createdAt ? new Date(createdAt) : null;
    setLabel(
      date && Number.isFinite(date.getTime())
        ? new Intl.DateTimeFormat(undefined, {
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
            month: "short",
            second: "2-digit",
          }).format(date)
        : ""
    );
  }, [createdAt]);

  if (!createdAt) {
    return null;
  }

  return (
    <time
      data-testid="message-timestamp"
      dateTime={createdAt}
      title={createdAt}
    >
      {label}
    </time>
  );
}

// Formats elapsed seconds compactly ("42s", "1m 12s", "12m") for the
// delegation timeline, where runs can now take up to 30 minutes.
function formatElapsedSeconds(totalSeconds: number): string {
  const seconds = Math.max(0, Math.round(totalSeconds));
  if (seconds < 60) {
    return `${seconds}s`;
  }
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return remainder ? `${minutes}m ${remainder}s` : `${minutes}m`;
}

// A clock that keeps moving between server polls. Durable progress only
// arrives every few seconds, so rendering the raw server value left the
// elapsed counter frozen for long stretches -- visually identical to a dead
// run. This anchors the last server value to the moment it arrived and ticks
// forward locally, resyncing on each real update.
function LiveCounter({ serverSeconds }: { serverSeconds: number }) {
  // Re-anchor whenever a fresh server value lands: hold the value we last
  // synced to and the wall-clock moment we saw it, updating both during render
  // (the documented "adjust state when a prop changes" pattern). A plain
  // effect would need serverSeconds in its body only to satisfy the linter.
  const anchorRef = useRef({ anchorMs: Date.now(), serverSeconds });
  if (anchorRef.current.serverSeconds !== serverSeconds) {
    anchorRef.current = { anchorMs: Date.now(), serverSeconds };
  }
  const [, setTick] = useState(0);

  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, []);

  return (
    <>
      {formatElapsedSeconds(
        serverSeconds + (Date.now() - anchorRef.current.anchorMs) / 1000
      )}
    </>
  );
}

// Only worth mentioning once the gap is long enough to feel like a stall.
const SILENCE_HINT_THRESHOLD_S = 90;

// Durable/platform-task progress lines are formatted server-side as
// "N. Title (status)" (see delegate-agent-framework.ts's stepLines), with
// status one of the plan step's real states. Parsing it back out lets the
// timeline show the actual per-step state (completed/running/pending/
// failed) instead of guessing from array position -- position-based "the
// last entry is always the current one" broke as soon as not-yet-started
// steps started appearing in the list (a pending step would otherwise be
// drawn as if it were actively running just because it happened to be
// last). Plain-chat/durable-task event lines (e.g. "[40s] step 1 completed")
// don't match this shape and fall back to the previous position-based
// treatment below.
const STEP_STATUS_SUFFIX_RE =
  /\((completed|running|pending|failed|skipped)\)\s*$/i;

function parseStepStatus(entry: string): string | undefined {
  return entry.match(STEP_STATUS_SUFFIX_RE)?.[1]?.toLowerCase();
}

// Compact "what is the run actually doing" metrics strip for a running
// durable delegation: tool calls made (with per-tool counts and any
// failures), model calls, and token usage. These come from the harness's
// tool_activity mirror (pipeline.extract_tool_activity) and answer the
// questions a bare step list cannot: how much work happened, which tools
// ran, and whether anything failed -- without expanding into the full
// timeline. Renders only when the harness reports the data (durable
// delegations); the direct /chat path has none.
function DelegationMetrics({
  liveStatus,
}: {
  liveStatus: {
    modelCalls?: number;
    tokensUsed?: number;
    toolActivity?: Array<{ error: boolean; step: number; tool: string }>;
  } | undefined;
}) {
  if (!liveStatus) {
    return null;
  }
  const activity = liveStatus.toolActivity ?? [];
  if (activity.length === 0 && !liveStatus.modelCalls && !liveStatus.tokensUsed) {
    return null;
  }
  const toolCounts = new Map<string, { count: number; failed: number }>();
  for (const call of activity) {
    const entry = toolCounts.get(call.tool) ?? { count: 0, failed: 0 };
    entry.count += 1;
    if (call.error) {
      entry.failed += 1;
    }
    toolCounts.set(call.tool, entry);
  }
  const topTools = [...toolCounts.entries()]
    .sort((a, b) => b[1].count - a[1].count)
    .slice(0, 4);
  const failedCalls = activity.filter((call) => call.error).length;
  const tokens = liveStatus.tokensUsed ?? 0;
  return (
    <div
      className="ml-5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground/80"
      data-testid="agent-framework-metrics"
    >
      <span className="flex items-center gap-1">
        <WrenchIcon className="size-3 shrink-0" />
        {activity.length} tool call{activity.length === 1 ? "" : "s"}
        {failedCalls > 0 ? (
          <span className="text-destructive">({failedCalls} failed)</span>
        ) : null}
      </span>
      {topTools.map(([tool, counts]) => (
        <span className="flex items-center gap-1" key={tool}>
          <span className="max-w-[160px] truncate" title={tool}>
            {tool}
          </span>
          <span className="text-muted-foreground/60">
            &times;{counts.count}
            {counts.failed > 0 ? (
              <span className="text-destructive"> ({counts.failed} err)</span>
            ) : null}
          </span>
        </span>
      ))}
      {typeof liveStatus.modelCalls === "number" && liveStatus.modelCalls > 0 ? (
        <span>
          {liveStatus.modelCalls} model call{liveStatus.modelCalls === 1 ? "" : "s"}
        </span>
      ) : null}
      {tokens > 0 ? (
        <span>
          {tokens >= 1000 ? `${Math.round(tokens / 100) / 10}k` : tokens} tokens
        </span>
      ) : null}
    </div>
  );
}

// Stop control for a running durable delegation. Posts to the chatbot's
// abort route, which cancels the harness platform task (gateway cancel +
// inner task_runner cancel at the next step boundary). Without this, a run
// whose step 1 failed kept grinding through every remaining step and the
// user had no way to halt it -- a failed chat run is a large time sink, so
// stopping one must be a first-class action.
function AbortDelegationButton({
  chatId,
  onStopped,
}: {
  chatId: string;
  onStopped: () => void;
}) {
  const [stopping, setStopping] = useState(false);

  const handleAbort = useCallback(async () => {
    if (stopping) {
      return;
    }
    setStopping(true);
    try {
      const response = await fetch(
        `${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/api/tasks/cancel?chatId=${encodeURIComponent(chatId)}`,
        { method: "POST" }
      );
      if (response.ok) {
        onStopped();
        return;
      }
      const body = (await response.json().catch(() => null)) as {
        error?: string;
      } | null;
      // 404 = nothing was running to stop; treat as already stopped.
      if (response.status === 404) {
        onStopped();
        return;
      }
      window.alert(body?.error ?? "Could not stop the task. Try again.");
    } catch {
      window.alert("Could not reach the server to stop the task.");
    } finally {
      setStopping(false);
    }
  }, [chatId, onStopped, stopping]);

  return (
    <button
      aria-label="Stop this delegated task"
      className="flex items-center gap-1.5 rounded-md border border-border/60 px-2 py-1 text-xs text-muted-foreground transition-colors hover:border-destructive/40 hover:text-destructive disabled:cursor-not-allowed disabled:opacity-50"
      data-testid="agent-framework-abort"
      disabled={stopping}
      onClick={handleAbort}
      title="Cancel the durable task. It stops after the current step; changes already applied to the host remain."
      type="button"
    >
      <OctagonXIcon className="size-3 shrink-0" />
      {stopping ? "Stopping..." : "Stop task"}
    </button>
  );
}

function ResumeDelegationControl({ chatId }: { chatId: string }) {
  const [correction, setCorrection] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);

  return (
    <form className="flex w-full flex-col gap-2" onSubmit={async (event) => {
      event.preventDefault();
      if (!correction.trim() || sending) return;
      setSending(true);
      setError("");
      try {
        const response = await fetch(
          `${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/api/tasks/resume?chatId=${encodeURIComponent(chatId)}`,
          { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ user_input: correction }) }
        );
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          setError(body?.error ?? "Could not resume the task.");
        } else {
          setSent(true);
        }
      } catch {
        setError("Could not reach the server.");
      } finally {
        setSending(false);
      }
    }}>
      <label className="text-sm font-medium" htmlFor={`correction-${chatId}`}>Task correction</label>
      <textarea
        id={`correction-${chatId}`}
        className="min-h-20 w-full rounded-md border bg-background p-2 text-sm"
        value={correction} maxLength={4000} disabled={sending || sent}
        onChange={(event) => setCorrection(event.target.value)}
      />
      <button className="flex w-fit items-center gap-2 rounded-md border px-3 py-2 text-sm disabled:opacity-50"
        type="submit" disabled={sending || sent || !correction.trim()}>
        <PlayIcon className="size-4" />{sent ? "Correction sent" : sending ? "Resuming..." : "Resume task"}
      </button>
      {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    </form>
  );
}

function WaitingText() {
  const { waitingStatus } = useDataStream();
  const waitingText = waitingStatus?.message ?? "Waiting...";
  // Live token burn on the plain-chat path: the route streams runnerTokensPerS
  // and tokensUsed in the waiting status, but this component previously only
  // rendered the message string, so the rate never displayed for non-delegated
  // chats. Render it like the delegation card's "N tok/s" strip.
  const runnerTokensPerS = waitingStatus?.runnerTokensPerS;
  const tokensUsed = waitingStatus?.tokensUsed;
  const showRate =
    typeof runnerTokensPerS === "number" && runnerTokensPerS > 0;
  const showTokens = typeof tokensUsed === "number" && tokensUsed > 0;

  return (
    <div className="flex min-h-[calc(13px*1.65)] min-w-0 flex-wrap items-center gap-x-2 text-[13px] leading-[1.65]">
      <Shimmer
        as="span"
        className="font-medium whitespace-normal break-words"
        duration={1}
      >
        {waitingText}
      </Shimmer>
      {showRate || showTokens ? (
        <span
          className="inline-flex shrink-0 items-center gap-1 font-mono text-muted-foreground/70 text-xs"
          data-testid="waiting-token-rate"
        >
          {showRate ? `${runnerTokensPerS.toFixed(0)} tok/s` : null}
          {showRate && showTokens ? " · " : null}
          {showTokens ? `${tokensUsed.toLocaleString()} tokens` : null}
        </span>
      ) : null}
    </div>
  );
}

function ToolApprovalActions({
  addToolApprovalResponse,
  approvalId,
}: {
  addToolApprovalResponse: UseChatHelpers<ChatMessage>["addToolApprovalResponse"];
  approvalId: string;
}) {
  const handleDeny = useCallback(() => {
    addToolApprovalResponse({
      approved: false,
      id: approvalId,
      reason: "User denied tool action",
    });
  }, [addToolApprovalResponse, approvalId]);

  const handleAllow = useCallback(() => {
    addToolApprovalResponse({
      approved: true,
      id: approvalId,
    });
  }, [addToolApprovalResponse, approvalId]);

  return (
    <div className="flex items-center justify-end gap-2 border-t px-4 py-3">
      <button
        className="rounded-md px-3 py-1.5 text-muted-foreground text-sm transition-colors hover:bg-muted hover:text-foreground"
        onClick={handleDeny}
        type="button"
      >
        Deny
      </button>
      <button
        className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground text-sm transition-colors hover:bg-primary/90"
        onClick={handleAllow}
        type="button"
      >
        Allow
      </button>
    </div>
  );
}

const PurePreviewMessage = ({
  addToolApprovalResponse,
  chatId,
  message,
  vote,
  isLoading,
  setMessages: _setMessages,
  regenerate: _regenerate,
  isReadonly,
  requiresScrollPadding: _requiresScrollPadding,
  onEdit,
}: {
  addToolApprovalResponse: UseChatHelpers<ChatMessage>["addToolApprovalResponse"];
  chatId: string;
  message: ChatMessage;
  vote: Vote | undefined;
  isLoading: boolean;
  setMessages: UseChatHelpers<ChatMessage>["setMessages"];
  regenerate: UseChatHelpers<ChatMessage>["regenerate"];
  isReadonly: boolean;
  requiresScrollPadding: boolean;
  onEdit?: (message: ChatMessage) => void;
}) => {
  const attachmentsFromMessage = message.parts.filter(
    (part) => part.type === "file"
  );

  const { delegationStatuses, setDelegationStatuses } = useDataStream();

  const isUser = message.role === "user";
  const isAssistant = message.role === "assistant";

  const hasAnyContent = message.parts?.some(
    (part) =>
      (part.type === "text" && part.text?.trim().length > 0) ||
      (part.type === "reasoning" &&
        "text" in part &&
        part.text?.trim().length > 0) ||
      part.type.startsWith("tool-")
  );
  const isThinking = isAssistant && isLoading && !hasAnyContent;
  const hasAssistantText = Boolean(
    isAssistant &&
      message.parts?.some(
        (part) => part.type === "text" && part.text?.trim().length > 0
      )
  );
  const attachments = attachmentsFromMessage.length > 0 && (
    <div
      className="flex flex-row justify-end gap-2"
      data-testid={"message-attachments"}
    >
      {attachmentsFromMessage.map((attachment) => (
        <PreviewAttachment
          attachment={{
            contentType: attachment.mediaType,
            name: attachment.filename ?? "file",
            url: attachment.url,
          }}
          key={attachment.url}
        />
      ))}
    </div>
  );

  const mergedReasoning = message.parts?.reduce(
    (acc, part) => {
      if (part.type === "reasoning" && part.text?.trim().length > 0) {
        return {
          isStreaming: "state" in part ? part.state === "streaming" : false,
          rendered: false,
          text: acc.text ? `${acc.text}\n\n${part.text}` : part.text,
        };
      }
      return acc;
    },
    { isStreaming: false, rendered: false, text: "" }
  ) ?? { isStreaming: false, rendered: false, text: "" };

  const parts = message.parts?.map((part, index) => {
    const { type } = part;
    const key = `message-${message.id}-part-${index}`;

    if (type === "reasoning") {
      if (!mergedReasoning.rendered && mergedReasoning.text) {
        mergedReasoning.rendered = true;
        return (
          <MessageReasoning
            isLoading={isLoading || mergedReasoning.isStreaming}
            key={key}
            reasoning={mergedReasoning.text}
          />
        );
      }
      return null;
    }

    if (type === "text") {
      const presentation = isAssistant
        ? presentAgentFrameworkOutput(part.text)
        : { content: part.text, isFailure: false, kind: "markdown" as const, verdict: undefined, verification: undefined };
      return (
        <MessageContent
          className={cn(
            "text-[13px] leading-[1.65]",
            {
              "w-fit max-w-[min(80%,56ch)] overflow-hidden break-words rounded-2xl rounded-br-lg border border-border/30 bg-gradient-to-br from-secondary to-muted px-3.5 py-2 shadow-[var(--shadow-card)]":
                message.role === "user",
            },
            presentation.isFailure &&
              "border-destructive/40 border-l-2 pl-3 text-destructive"
          )}
          data-testid="message-content"
          key={key}
        >
          <VerificationResult verdict={presentation.verdict} verification={presentation.verification} />
          {presentation.kind === "failure" ? (
            <div className="flex flex-col gap-2 whitespace-pre-wrap break-words">
              {presentation.content.split("\n\n").map((paragraph) => (
                <p key={paragraph}>{paragraph}</p>
              ))}
            </div>
          ) : (
            <MessageResponse>
              {sanitizeText(presentation.content)}
            </MessageResponse>
          )}
        </MessageContent>
      );
    }

    if (type === "tool-getWeather") {
      const { toolCallId, state } = part;
      const approvalId = (part as { approval?: { id: string } }).approval?.id;
      const isDenied =
        state === "output-denied" ||
        (state === "approval-responded" &&
          (part as { approval?: { approved?: boolean } }).approval?.approved ===
            false);
      const widthClass = "w-[min(100%,450px)]";

      if (state === "output-available") {
        return (
          <div className={widthClass} key={toolCallId}>
            <Weather weatherAtLocation={part.output} />
          </div>
        );
      }

      if (isDenied) {
        return (
          <div className={widthClass} key={toolCallId}>
            <Tool className="w-full" defaultOpen={true}>
              <ToolHeader state="output-denied" type="tool-getWeather" />
              <ToolContent>
                <div className="px-4 py-3 text-muted-foreground text-sm">
                  Weather lookup was denied.
                </div>
              </ToolContent>
            </Tool>
          </div>
        );
      }

      if (state === "approval-responded") {
        return (
          <div className={widthClass} key={toolCallId}>
            <Tool className="w-full" defaultOpen={true}>
              <ToolHeader state={state} type="tool-getWeather" />
              <ToolContent>
                <ToolInput input={part.input} />
              </ToolContent>
            </Tool>
          </div>
        );
      }

      return (
        <div className={widthClass} key={toolCallId}>
          <Tool className="w-full" defaultOpen={true}>
            <ToolHeader state={state} type="tool-getWeather" />
            <ToolContent>
              {(state === "input-available" ||
                state === "approval-requested") && (
                <ToolInput input={part.input} />
              )}
              {state === "approval-requested" && approvalId && (
                <ToolApprovalActions
                  addToolApprovalResponse={addToolApprovalResponse}
                  approvalId={approvalId}
                />
              )}
            </ToolContent>
          </Tool>
        </div>
      );
    }

    if (type === "tool-delegateToAgentFramework") {
      const { state, toolCallId } = part;
      // The harness run can take several minutes with no AI SDK step finishing
      // in between, so while it is running we surface the latest polled
      // progress message (set via onProgress -> data-waiting-status) instead
      // of leaving the tool card static and silent.
      const isRunning = state === "input-available";
      // Keyed on this card's own tool-call id so concurrent delegations each
      // show their own progress instead of fighting over one shared line.
      const liveStatus = isRunning ? delegationStatuses[toolCallId] : undefined;
      // Show every plan step (parse_plan caps plans at 12 steps, so this
      // never turns into an unbounded wall of text) rather than only the
      // last 5 -- with per-step status now parsed from each entry, trimming
      // to a tail would hide completed early steps the user asked to see
      // ("a summary of each step and witness the progression").
      const timelineEntries = liveStatus?.history ?? [];
      const silentSinceS = liveStatus?.silentSinceS;
      // Live runner decode rate (local Basalt /status): while the runner is
      // actively generating, a long quiet stretch is healthy generation, not
      // a suspected stall -- show the rate instead of the silence hint.
      const runnerTokensPerS = liveStatus?.runnerTokensPerS;
      const runnerGenerating =
        liveStatus?.runnerBusy === true &&
        typeof runnerTokensPerS === "number" &&
        runnerTokensPerS > 0;
      const showSilenceHint =
        !runnerGenerating &&
        typeof silentSinceS === "number" &&
        silentSinceS >= SILENCE_HINT_THRESHOLD_S;
      const stepCaption =
        liveStatus?.maxIterations && liveStatus.maxIterations > 0
          ? `step ${liveStatus.iteration}/${liveStatus.maxIterations}`
          : undefined;
      // callAgentFramework never throws: every failure path (HTTP error,
      // timeout, unreachable service) is caught and returned as a descriptive
      // string so the model can react to it. That means the AI SDK always
      // reports state "output-available", which would otherwise render a
      // misleading green "Completed" badge on a collapsed card for a run that
      // actually failed. Detect those strings and render them as an error.
      const outputText =
        state === "output-available" && typeof part.output === "string"
          ? part.output
          : undefined;
      if (isRunning) {
        // When the harness is streaming rich data (narration fragments,
        // tool activity, failures), render the horizontal card carousel
        // instead of the single-column timeline: the user gets several
        // scannable cards (precedence-ordered, alt-row colored, individually
        // hideable) instead of one long list. Falls back to the classic
        // single-column view when there is nothing card-shaped yet.
        const streamCards = buildStreamCards(liveStatus);
        if (streamCards.length > 0) {
          return (
            <div
              aria-live="polite"
              className="my-1 flex w-full max-w-[720px] flex-col gap-2 py-1"
              data-testid="agent-framework-progress"
              key={toolCallId}
            >
              <div className="flex min-w-0 items-center gap-2 text-[13px] leading-[1.65] text-muted-foreground">
                <ClockIcon className="size-3.5 shrink-0 animate-pulse" />
                <Shimmer as="span" className="min-w-0 font-medium" duration={1}>
                  {liveStatus?.message ?? "Working on the delegated task..."}
                </Shimmer>
                {typeof liveStatus?.elapsedS === "number" ? (
                  <span className="ml-auto shrink-0 text-xs">
                    <LiveCounter serverSeconds={liveStatus.elapsedS} /> elapsed
                  </span>
                ) : null}
              </div>
              <DelegationStreamCards
                chatId={chatId}
                liveStatus={liveStatus}
                onAbort={() => {
                  setDelegationStatuses((current) => {
                    if (!(toolCallId in current)) {
                      return current;
                    }
                    const next = { ...current };
                    delete next[toolCallId];
                    return next;
                  });
                }}
              />
              {liveStatus?.message.startsWith("Paused for your input:") ? (
                <ResumeDelegationControl chatId={chatId} />
              ) : null}
              {showSilenceHint ? (
                <div
                  className="ml-5 flex items-center gap-1.5 text-xs text-muted-foreground/70"
                  data-testid="agent-framework-silence-hint"
                >
                  <ActivityIcon className="size-3 shrink-0 animate-pulse" />
                  <span>
                    Still working &mdash; no new output for{" "}
                    <LiveCounter serverSeconds={silentSinceS ?? 0} />. Long
                    tool calls and model thinking can be quiet.
                  </span>
                </div>
              ) : null}
              {runnerGenerating ? (
                <div
                  className="ml-5 flex items-center gap-1.5 text-xs text-muted-foreground/70"
                  data-testid="agent-framework-runner-rate"
                >
                  <ActivityIcon className="size-3 shrink-0 animate-pulse" />
                  <span>
                    Model is generating &mdash;{" "}
                    {runnerTokensPerS.toFixed(0)} tok/s.
                  </span>
                </div>
              ) : null}
            </div>
          );
        }
        return (
          <div
            aria-live="polite"
            className="my-1 flex w-full max-w-[720px] flex-col gap-2 py-1"
            data-testid="agent-framework-progress"
            key={toolCallId}
          >
            <div className="flex min-w-0 items-center gap-2 text-[13px] leading-[1.65] text-muted-foreground">
              <ClockIcon className="size-3.5 shrink-0 animate-pulse" />
              <Shimmer as="span" className="min-w-0 font-medium" duration={1}>
                {liveStatus?.message ?? "Working on the delegated task..."}
              </Shimmer>
              <span className="ml-auto shrink-0">
                <AbortDelegationButton
                  chatId={chatId}
                  onStopped={() => {
                    // Drop this card's live status so the card settles
                    // instead of polling a task that is being cancelled.
                    setDelegationStatuses((current) => {
                      if (!(toolCallId in current)) {
                        return current;
                      }
                      const next = { ...current };
                      delete next[toolCallId];
                      return next;
                    });
                  }}
                />
              </span>
            </div>
            {showSilenceHint ? (
              <div
                className="ml-5 flex items-center gap-1.5 text-xs text-muted-foreground/70"
                data-testid="agent-framework-silence-hint"
              >
                <ActivityIcon className="size-3 shrink-0 animate-pulse" />
                <span>
                  Still working &mdash; no new output for{" "}
                  <LiveCounter serverSeconds={silentSinceS ?? 0} />. Long
                  tool calls and model thinking can be quiet.
                </span>
              </div>
            ) : null}
            {runnerGenerating ? (
              <div
                className="ml-5 flex items-center gap-1.5 text-xs text-muted-foreground/70"
                data-testid="agent-framework-runner-rate"
              >
                <ActivityIcon className="size-3 shrink-0 animate-pulse" />
                <span>
                  Model is generating &mdash;{" "}
                  {runnerTokensPerS.toFixed(0)} tok/s.
                </span>
              </div>
            ) : null}
            <DelegationMetrics liveStatus={liveStatus} />
            {timelineEntries.length > 0 && (
              <div className="ml-5 border-border/60 border-l pl-3">
                {stepCaption ? (
                  <div className="mb-1.5 flex items-center gap-1.5 text-muted-foreground text-xs">
                    <span>{stepCaption}</span>
                    {typeof liveStatus?.elapsedS === "number" ? (
                      <>
                        <span aria-hidden="true">&middot;</span>
                        <span>
                          <LiveCounter
                            serverSeconds={liveStatus.elapsedS}
                          />{" "}
                          elapsed
                        </span>
                      </>
                    ) : null}
                  </div>
                ) : null}
                <ol className="flex flex-col gap-1">
                  {timelineEntries.map((entry, entryIndex) => {
                    const parsedStatus = parseStepStatus(entry);
                    // Fall back to the old position-based guess only for
                    // entries with no explicit status word (plain-chat and
                    // durable-task event lines, e.g. "[40s] executing step
                    // 1..."), since those never report a pending step ahead
                    // of the current one.
                    const isCurrent =
                      parsedStatus === undefined
                        ? entryIndex === timelineEntries.length - 1
                        : parsedStatus === "running";
                    const isPending = parsedStatus === "pending";
                    const isFailed = parsedStatus === "failed";
                    return (
                      <li
                        className="flex items-start gap-2 text-sm"
                        key={entry}
                      >
                        {isCurrent ? (
                          <>
                            <ClockIcon className="mt-0.5 size-3.5 shrink-0 animate-pulse text-muted-foreground" />
                            <Shimmer
                              as="span"
                              className="font-medium"
                              duration={1}
                            >
                              {entry}
                            </Shimmer>
                          </>
                        ) : isPending ? (
                          <>
                            <CircleDashedIcon className="mt-0.5 size-3.5 shrink-0 text-muted-foreground/40" />
                            <span className="text-muted-foreground/60">
                              {entry}
                            </span>
                          </>
                        ) : isFailed ? (
                          <>
                            <XCircleIcon className="mt-0.5 size-3.5 shrink-0 text-destructive" />
                            <span className="text-destructive">{entry}</span>
                          </>
                        ) : (
                          <>
                            <CheckCircleIcon className="mt-0.5 size-3.5 shrink-0 text-muted-foreground/70" />
                            <span className="text-muted-foreground">
                              {entry}
                            </span>
                          </>
                        )}
                      </li>
                    );
                  })}
                </ol>
              </div>
            )}
          </div>
        );
      }

      if (state === "output-available" && outputText) {
        const presentation = presentAgentFrameworkOutput(outputText);
        if (hasAssistantText) {
          return <VerificationResult key={toolCallId} verdict={presentation.verdict} verification={presentation.verification} />;
        }
        return (
          <MessageContent
            className={cn("text-[13px] leading-[1.65]", {
              "border-destructive/40 border-l-2 pl-3 text-destructive":
                presentation.isFailure,
            })}
            data-testid="agent-framework-report"
            key={toolCallId}
          >
            <VerificationResult verdict={presentation.verdict} verification={presentation.verification} />
            <MessageResponse>
              {sanitizeText(presentation.content)}
            </MessageResponse>
          </MessageContent>
        );
      }

      if (state === "output-error") {
        return (
          <p
            className="border-destructive/40 border-l-2 pl-3 text-[13px] leading-[1.65] text-destructive"
            key={toolCallId}
          >
            {part.errorText}
          </p>
        );
      }

      return null;
    }

    if (type === "dynamic-tool") {
      const toolPart = part as DynamicToolUIPart;
      const { state, toolCallId, toolName } = toolPart;
      const title = toolName
        .replace(/^[^-]+-/, "")
        .replace(/([a-z])([A-Z])/g, "$1 $2")
        .replace(/_/g, " ");
      const showInput =
        state === "input-available" ||
        state === "input-streaming" ||
        state === "approval-requested" ||
        state === "approval-responded";
      const input = "input" in toolPart ? toolPart.input : undefined;
      const output = "output" in toolPart ? toolPart.output : undefined;
      const errorText =
        "errorText" in toolPart ? toolPart.errorText : undefined;

      return (
        <Tool
          className="w-[min(100%,720px)]"
          defaultOpen={state !== "output-available"}
          key={toolCallId}
        >
          <ToolHeader
            state={state}
            title={title}
            toolName={toolName}
            type="dynamic-tool"
          />
          <ToolContent>
            {showInput && input !== undefined && <ToolInput input={input} />}
            {state === "output-available" && (
              <ToolOutput errorText={undefined} output={output} />
            )}
            {state === "output-error" && (
              <ToolOutput errorText={errorText} output={undefined} />
            )}
          </ToolContent>
        </Tool>
      );
    }

    if (type === "tool-createDocument") {
      const { toolCallId } = part;

      if (part.output && "error" in part.output) {
        return (
          <div
            className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-500 dark:bg-red-950/50"
            key={toolCallId}
          >
            Error creating document: {String(part.output.error)}
          </div>
        );
      }

      return (
        <DocumentPreview
          isReadonly={isReadonly}
          key={toolCallId}
          result={part.output}
        />
      );
    }

    if (type === "tool-updateDocument") {
      const { toolCallId } = part;

      if (part.output && "error" in part.output) {
        return (
          <div
            className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-500 dark:bg-red-950/50"
            key={toolCallId}
          >
            Error updating document: {String(part.output.error)}
          </div>
        );
      }

      return (
        <div className="relative" key={toolCallId}>
          <DocumentPreview
            args={{ ...part.output, isUpdate: true }}
            isReadonly={isReadonly}
            result={part.output}
          />
        </div>
      );
    }

    if (type === "tool-requestSuggestions") {
      const { toolCallId, state } = part;

      return (
        <Tool
          className="w-[min(100%,450px)]"
          defaultOpen={true}
          key={toolCallId}
        >
          <ToolHeader state={state} type="tool-requestSuggestions" />
          <ToolContent>
            {state === "input-available" && <ToolInput input={part.input} />}
            {state === "output-available" && (
              <ToolOutput
                errorText={undefined}
                output={
                  "error" in part.output ? (
                    <div className="rounded border p-2 text-red-500">
                      Error: {String(part.output.error)}
                    </div>
                  ) : (
                    <DocumentToolResult
                      isReadonly={isReadonly}
                      result={part.output}
                      type="request-suggestions"
                    />
                  )
                }
              />
            )}
          </ToolContent>
        </Tool>
      );
    }

    return null;
  });

  const actions = !isReadonly && (
    <MessageActions
      chatId={chatId}
      isLoading={isLoading}
      key={`action-${message.id}`}
      message={message}
      onEdit={onEdit ? () => onEdit(message) : undefined}
      vote={vote}
    />
  );

  const content = isThinking ? (
    <WaitingText />
  ) : (
    <>
      {attachments}
      {parts}
      {isAssistant && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
          <span
            data-testid="message-model-name"
            title={message.metadata?.model}
          >
            {message.metadata?.modelName ??
              message.metadata?.model ??
              "Model not recorded"}
          </span>
          {Boolean(message.metadata?.createdAt) && (
            <span aria-hidden="true">·</span>
          )}
          <MessageTimestamp createdAt={message.metadata?.createdAt} />
        </div>
      )}
      {actions}
    </>
  );

  return (
    <div
      className={cn(
        "group/message w-full",
        !isAssistant && "animate-[fade-up_0.25s_cubic-bezier(0.22,1,0.36,1)]"
      )}
      data-role={message.role}
      data-testid={`message-${message.role}`}
    >
      <div
        className={cn(
          isUser ? "flex flex-col items-end gap-2" : "flex items-start gap-3"
        )}
      >
        {isAssistant && (
          <div className="flex h-[calc(13px*1.65)] shrink-0 items-center">
            <div className="flex size-7 items-center justify-center rounded-lg bg-muted/60 text-muted-foreground ring-1 ring-border/50">
              <SparklesIcon size={13} />
            </div>
          </div>
        )}
        {isAssistant ? (
          <div className="flex min-w-0 flex-1 flex-col gap-2">{content}</div>
        ) : (
          content
        )}
      </div>
    </div>
  );
};

export const PreviewMessage = PurePreviewMessage;

export const ThinkingMessage = () => (
  <div
    className="group/message w-full"
    data-role="assistant"
    data-testid="message-assistant-loading"
  >
    <div className="flex items-start gap-3">
      <div className="flex h-[calc(13px*1.65)] shrink-0 items-center">
        <div className="flex size-7 items-center justify-center rounded-lg bg-muted/60 text-muted-foreground ring-1 ring-border/50">
          <SparklesIcon size={13} />
        </div>
      </div>

      <WaitingText />
    </div>
  </div>
);
