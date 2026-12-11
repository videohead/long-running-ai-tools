"use client";
import type { UseChatHelpers } from "@ai-sdk/react";
import type { DynamicToolUIPart } from "ai";
import { CheckCircleIcon, CircleDashedIcon, ClockIcon, XCircleIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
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
import { DocumentToolResult } from "./document";
import { DocumentPreview } from "./document-preview";
import { SparklesIcon } from "./icons";
import { MessageActions } from "./message-actions";
import { MessageReasoning } from "./message-reasoning";
import { PreviewAttachment } from "./preview-attachment";
import { Weather } from "./weather";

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
const STEP_STATUS_SUFFIX_RE = /\((completed|running|pending|failed|skipped)\)\s*$/i;

function parseStepStatus(entry: string): string | undefined {
  return entry.match(STEP_STATUS_SUFFIX_RE)?.[1]?.toLowerCase();
}

function WaitingText() {
  const { waitingStatus } = useDataStream();
  const waitingText = waitingStatus?.message ?? "Waiting...";

  return (
    <div className="flex min-h-[calc(13px*1.65)] min-w-0 items-center text-[13px] leading-[1.65]">
      <Shimmer
        as="span"
        className="font-medium whitespace-normal break-words"
        duration={1}
      >
        {waitingText}
      </Shimmer>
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

  const { waitingStatus } = useDataStream();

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
  // A running delegation makes hasAnyContent true (the tool part exists),
  // which would otherwise unmount the root WaitingText and leave no visible
  // progress anywhere while the harness runs. Keep the live status visible
  // at the message level until the delegation resolves.
  const isDelegationRunning = Boolean(
    isAssistant &&
      isLoading &&
      message.parts?.some(
        (part) =>
          part.type === "tool-delegateToAgentFramework" &&
          part.state === "input-available"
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
      return (
        <MessageContent
          className={cn("text-[13px] leading-[1.65]", {
            "w-fit max-w-[min(80%,56ch)] overflow-hidden break-words rounded-2xl rounded-br-lg border border-border/30 bg-gradient-to-br from-secondary to-muted px-3.5 py-2 shadow-[var(--shadow-card)]":
              message.role === "user",
          })}
          data-testid="message-content"
          key={key}
        >
          <MessageResponse>{sanitizeText(part.text)}</MessageResponse>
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
      const liveStatus = isRunning ? waitingStatus : undefined;
      // Show every plan step (parse_plan caps plans at 12 steps, so this
      // never turns into an unbounded wall of text) rather than only the
      // last 5 -- with per-step status now parsed from each entry, trimming
      // to a tail would hide completed early steps the user asked to see
      // ("a summary of each step and witness the progression").
      const timelineEntries = liveStatus?.history ?? [];
      const stepCaption =
        liveStatus?.maxIterations && liveStatus.maxIterations > 0
          ? `step ${liveStatus.iteration}/${liveStatus.maxIterations}${
              typeof liveStatus.elapsedS === "number"
                ? ` \u00b7 ${formatElapsedSeconds(liveStatus.elapsedS)} elapsed`
                : ""
            }`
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
      const isFailure = Boolean(
        outputText &&
          (outputText.startsWith("Agent Framework returned HTTP") ||
            outputText.startsWith("The Agent Framework request timed out.") ||
            outputText.startsWith("The Agent Framework request failed"))
      );
      const displayState = isFailure ? "output-error" : state;

      return (
        <Tool
          className="w-[min(100%,720px)]"
          defaultOpen={state !== "output-available" || isFailure}
          key={toolCallId}
        >
          <ToolHeader
            state={displayState}
            title="Agent Framework"
            toolName="Agent Framework"
            type="dynamic-tool"
          />
          {isRunning && (
            // Rendered outside the collapsible ToolContent so live progress
            // stays visible even when the card is collapsed; the header's
            // static "Running" badge alone was indistinguishable from a hang.
            <div className="border-t px-3 py-2">
              {stepCaption ? (
                <div className="mb-1.5 text-muted-foreground text-xs">
                  {stepCaption}
                </div>
              ) : null}
              {timelineEntries.length > 0 ? (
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
              ) : (
                <Shimmer
                  as="div"
                  className="text-muted-foreground text-sm"
                  duration={1}
                >
                  {liveStatus?.message ?? "Working on the delegated task..."}
                </Shimmer>
              )}
            </div>
          )}
          <ToolContent>
            {/* ToolInput intentionally not rendered here: the delegation
                request is a large multi-step prompt, and dumping it as JSON
                pushes live progress below the fold. Inputs are already
                recorded in the structured chat.tool.call logs. */}
            {state === "output-available" && isFailure && (
              <ToolOutput errorText={outputText} output={undefined} />
            )}
            {state === "output-available" && !isFailure && (
              <ToolOutput errorText={undefined} output={part.output} />
            )}
            {state === "output-error" && (
              <ToolOutput errorText={part.errorText} output={undefined} />
            )}
          </ToolContent>
        </Tool>
      );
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
      {isDelegationRunning && <WaitingText />}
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
