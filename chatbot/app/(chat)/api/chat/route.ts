import { geolocation, ipAddress } from "@vercel/functions";
import {
  convertToModelMessages,
  createUIMessageStream,
  createUIMessageStreamResponse,
  generateId,
  hasToolCall,
  isStepCount,
  streamText,
  type ToolSet,
  toUIMessageStream,
} from "ai";
import { context, SpanStatusCode, trace } from "@opentelemetry/api";
import { checkBotId } from "botid/server";
import { after } from "next/server";
import { createResumableStreamContext } from "resumable-stream";
import { auth, type UserType } from "@/app/(auth)/auth";
import { classifyUpstreamErrorMessage } from "@/lib/ai/classify-upstream-error";
import { entitlementsByUserType } from "@/lib/ai/entitlements";
import {
  getAllowedModelIds,
  getCapabilities,
  getDefaultChatModel,
  getModelAvailability,
  getModelConfig,
  getToolOrchestrationModelId,
} from "@/lib/ai/litellm";
import { resolveAvailableModelId } from "@/lib/ai/models";
import { type RequestHints, systemPrompt } from "@/lib/ai/prompts";
import { getLanguageModel } from "@/lib/ai/providers";
import {
  formatChatMemoryContext,
  searchChatMemory,
  storeChatMemory,
} from "@/lib/ai/chat-memory";
import { createDocument } from "@/lib/ai/tools/create-document";
import {
  callAgentFrameworkPlatformTask,
  createAgentFrameworkTool,
  registerDurableTask,
} from "@/lib/ai/tools/delegate-agent-framework";
import { editDocument } from "@/lib/ai/tools/edit-document";
import { getWeather } from "@/lib/ai/tools/get-weather";
import { requestSuggestions } from "@/lib/ai/tools/request-suggestions";
import { updateDocument } from "@/lib/ai/tools/update-document";
import { isProductionEnvironment } from "@/lib/constants";
import {
  createStreamId,
  deleteChatById,
  getChatById,
  getMessageCountByUserId,
  getMessagesByChatId,
  saveChat,
  saveMessages,
  updateChatTitleById,
  updateMessage,
} from "@/lib/db/queries";
import type { DBMessage } from "@/lib/db/schema";
import { ChatbotError } from "@/lib/errors";
import { logger } from "@/lib/logger";
import { persistMessageParts } from "@/lib/message-attribution";
import { checkIpRateLimit } from "@/lib/ratelimit";
import type { ChatMessage, WaitingStatusData } from "@/lib/types";
import { convertToUIMessages, generateUUID } from "@/lib/utils";
import { generateTitleFromUserMessage } from "../../actions";
import { type PostRequestBody, postRequestBodySchema } from "./schema";

// Must stay above delegate-agent-framework.ts's HARNESS_RUN_BUDGET_MS (which
// itself tracks agent-framework-service's MAX_RUN_SECONDS) so a long harness
// delegation isn't cut off by the route itself before that budget expires.
export const maxDuration = 1860;

const HEALTH_CHECK_DELAY_MS = 9000;

/**
 * Parse a LiteLLM or streaming error into a concise, user-facing message.
 * LiteLLM wraps upstream failures in deeply nested escaped JSON; this
 * extracts the actionable part so users (and models) can act on it.
 *
 * Pattern matching lives in classify-upstream-error.ts, shared with the
 * Agent Framework delegation path (delegate-agent-framework.ts) so the same
 * upstream failure (e.g. a LiteLLM routing exhaustion) is
 * classified and attributed the same way regardless of which path hit it.
 */
function formatStreamError(error: unknown): string {
  const msg =
    error instanceof Error ? error.message : String(error ?? "Unknown error");
  return classifyUpstreamErrorMessage(msg);
}

// Host/MCP tool execution lives in the agent-framework harness (the "brain"),
// not in this frontend. The chatbot only exposes delegateToAgentFramework for
// agentic work; filesystem/docker/browser/system tools run inside the harness.
// See ../docs/new-architecture.md (the platform architecture doc, now at
// core-services/docs/new-architecture.md).

function createMessageMetadataHandler({
  modelId,
  modelName,
}: {
  modelId: string;
  modelName: string;
}) {
  const createdAt = new Date().toISOString();

  return ({ part }: { part: { type: string } }) => {
    if (part.type === "start" || part.type === "finish") {
      return {
        createdAt,
        model: modelId,
        modelName,
      };
    }
  };
}

function isModelStreamActivity(chunk: { type: string }) {
  return !["start", "start-step", "finish-step", "finish", "raw"].includes(
    chunk.type
  );
}

function getStreamContext() {
  try {
    return createResumableStreamContext({ waitUntil: after });
  } catch {
    return null;
  }
}

export { getStreamContext };

export async function POST(request: Request) {
  const startedAt = Date.now();
  const runId = crypto.randomUUID();
  let requestBody: PostRequestBody;

  try {
    const json = await request.json();
    requestBody = postRequestBodySchema.parse(json);
  } catch (err) {
    logger.warn("chat.post.bad_request", {
      durationMs: Date.now() - startedAt,
      error: err instanceof Error ? err.message : String(err),
    });
    return new ChatbotError("bad_request:api").toResponse();
  }

  try {
    const {
      id,
      message,
      messages,
      selectedChatModel,
      selectedVisibilityType,
    } = requestBody;

    logger.info("chat.post.start", {
      body: process.env.CHATBOT_LOG_BODIES === "true" ? requestBody : undefined,
      chatId: id,
      hasApprovalMessages: Boolean(messages),
      messageId: message?.id,
      messagePartCount: message?.parts?.length,
      runId,
      selectedChatModel,
      selectedVisibilityType,
    });

    const [botIdResult, session] = await Promise.all([
      checkBotId().catch(() => null),
      auth(),
    ]);

    if (botIdResult?.isBot) {
      logger.warn("chat.post.rejected", {
        chatId: id,
        durationMs: Date.now() - startedAt,
        reason: "bot-detected",
      });
      return new ChatbotError("forbidden:api").toResponse();
    }

    if (!session?.user) {
      logger.warn("chat.post.rejected", {
        chatId: id,
        durationMs: Date.now() - startedAt,
        reason: "missing-session",
      });
      return new ChatbotError("unauthorized:chat").toResponse();
    }

    const allowedModelIds = await getAllowedModelIds();
    let chatModel = resolveAvailableModelId(
      selectedChatModel,
      Array.from(allowedModelIds),
      getDefaultChatModel()
    );

    await checkIpRateLimit(ipAddress(request));

    const userType: UserType = session.user.type;

    const messageCount = await getMessageCountByUserId({
      differenceInHours: 1,
      id: session.user.id,
    });

    if (messageCount >= entitlementsByUserType[userType].maxMessagesPerHour) {
      logger.warn("chat.post.rejected", {
        chatId: id,
        durationMs: Date.now() - startedAt,
        messageCount,
        reason: "rate-limit",
        userId: session.user.id,
        userType,
      });
      return new ChatbotError("rate_limit:chat").toResponse();
    }

    const isToolApprovalFlow = Boolean(messages);

    const chat = await getChatById({ id });
    let messagesFromDb: DBMessage[] = [];
    let titlePromise: Promise<string> | null = null;

    if (chat) {
      if (chat.userId !== session.user.id) {
        logger.warn("chat.post.rejected", {
          chatId: id,
          durationMs: Date.now() - startedAt,
          reason: "chat-owner-mismatch",
          userId: session.user.id,
        });
        return new ChatbotError("forbidden:chat").toResponse();
      }
      messagesFromDb = await getMessagesByChatId({ id });
    } else if (message?.role === "user") {
      await saveChat({
        id,
        title: "New chat",
        userId: session.user.id,
        visibility: selectedVisibilityType,
      });
      titlePromise = generateTitleFromUserMessage({ message });
    }

    let uiMessages: ChatMessage[];

    if (isToolApprovalFlow && messages) {
      const dbMessages = convertToUIMessages(messagesFromDb);
      const approvalStates = new Map(
        messages.flatMap(
          (m) =>
            m.parts
              ?.filter(
                (p: Record<string, unknown>) =>
                  p.state === "approval-responded" ||
                  p.state === "output-denied"
              )
              .map((p: Record<string, unknown>) => [
                String(p.toolCallId ?? ""),
                p,
              ]) ?? []
        )
      );
      uiMessages = dbMessages.map((msg) => ({
        ...msg,
        parts: msg.parts.map((part) => {
          if (
            "toolCallId" in part &&
            approvalStates.has(String(part.toolCallId))
          ) {
            return { ...part, ...approvalStates.get(String(part.toolCallId)) };
          }
          return part;
        }),
      })) as ChatMessage[];
    } else {
      uiMessages = [
        ...convertToUIMessages(messagesFromDb),
        message as ChatMessage,
      ];
    }

    const { longitude, latitude, city, country } = geolocation(request);

    const requestHints: RequestHints = {
      city,
      country,
      latitude,
      longitude,
    };

    if (message?.role === "user") {
      await saveMessages({
        messages: [
          {
            attachments: [],
            chatId: id,
            createdAt: new Date(),
            id: message.id,
            parts: message.parts,
            role: "user",
          },
        ],
      });
    }

    let modelConfig = await getModelConfig(chatModel as string);
    const modelCapabilities = await getCapabilities();
    let capabilities = modelCapabilities[chatModel as string];
    const selectedTurnModel = chatModel;
    if (capabilities?.tools !== true) {
      const orchestrationModel = await getToolOrchestrationModelId(chatModel);
      if (orchestrationModel) {
        chatModel = orchestrationModel;
        modelConfig = await getModelConfig(chatModel);
        capabilities = modelCapabilities[chatModel];
      }
    }
    const isReasoningModel = capabilities?.reasoning === true;
    const supportsTools = capabilities?.tools === true;
    const platformOperator = new Set(
      (process.env.CHATBOT_PLATFORM_OPERATOR_USER_IDS ?? "")
        .split(",")
        .map((value) => value.trim())
        .filter(Boolean)
    ).has(session.user.id);
    const latestUserText = message?.parts
      ?.filter((part) => part.type === "text")
      .map((part) => part.text)
      .join(" ")
      .trim() ?? "";
    const forceDurableDelegation =
      platformOperator && latestUserText.toLowerCase().startsWith("/durable ");

    const modelMessages = await convertToModelMessages(uiMessages);

    logger.info("chat.post.model_ready", {
      capability: capabilities,
      chatId: id,
      durationMs: Date.now() - startedAt,
      isReasoningModel,
      modelMessageCount: modelMessages.length,
      requestedModel: selectedChatModel,
      resolvedModel: chatModel,
      selectedTurnModel,
      supportsTools,
      userId: session.user.id,
    });

    const stream = createUIMessageStream<ChatMessage>({
      execute: async ({ writer: dataStream }) => {
        const modelName = modelConfig?.name ?? chatModel;
        let hasModelActivity = false;
        let healthCheckTimer: ReturnType<typeof setTimeout> | undefined;

        const clearHealthCheckTimer = () => {
          if (healthCheckTimer) {
            clearTimeout(healthCheckTimer);
          }
        };

        const writeWaitingStatus = (
          phase: WaitingStatusData["phase"],
          messageText: string
        ) => {
          if (hasModelActivity && phase !== "thinking") {
            return;
          }
          dataStream.write({
            data: {
              message: messageText,
              modelId: chatModel,
              modelName,
              phase,
            },
            transient: true,
            type: "data-waiting-status",
          });
        };

        writeWaitingStatus("waiting", "Waiting...");

        healthCheckTimer = setTimeout(() => {
          getModelAvailability(chatModel)
            .then((availability) => {
              if (availability === "impacted") {
                writeWaitingStatus(
                  "health",
                  `${modelName} may be slow or unavailable right now...`
                );
              } else {
                writeWaitingStatus("still-waiting", "Still waiting...");
              }
            })
            .catch(() => {
              writeWaitingStatus("still-waiting", "Still waiting...");
            });
        }, HEALTH_CHECK_DELAY_MS);

        const markModelActive = () => {
          if (hasModelActivity) {
            return;
          }
          hasModelActivity = true;
          clearHealthCheckTimer();
          writeWaitingStatus("thinking", "Thinking...");
        };

        const stopWaitingStatus = () => {
          hasModelActivity = true;
          clearHealthCheckTimer();
        };

        const tools: ToolSet = {
          createDocument: createDocument({
            dataStream,
            modelId: chatModel,
            session,
          }),
          // Deliberately do not forward chatModel here: the harness's own
          // resolve_model() health-checks LiteLLM and picks a known
          // tool-capable, currently-healthy model for multi-step host work.
          // Forwarding the chat picker's model would let a user's casual
          // chat selection (or an unreliable provider) override that
          // safeguard for sensitive filesystem/tool-calling runs.
          delegateToAgentFramework: createAgentFrameworkTool(
            id,
            undefined,
            {
              dataStream,
              modelName,
              runId,
            },
            platformOperator
              ? { subjectId: session.user.id }
              : undefined,
            latestUserText,
            session.user.id
          ),
          editDocument: editDocument({ dataStream, session }),
          getWeather,
          requestSuggestions: requestSuggestions({
            dataStream,
            modelId: chatModel,
            session,
          }),
          updateDocument: updateDocument({
            dataStream,
            modelId: chatModel,
            session,
          }),
        };

        const memoryQuery = message?.parts
          ?.filter((part) => part.type === "text")
          .map((part) => part.text)
          .join(" ")
          .slice(0, 500) ?? "";
        let memoryContext = "";
        if (memoryQuery) {
          try {
            const memoryRows = await searchChatMemory({
              chatId: id,
              query: memoryQuery,
              userId: session.user.id,
            });
            memoryContext = formatChatMemoryContext(memoryRows);
            if (memoryRows.length > 0) {
              logger.info("chat.memory.retrieved", {
                chatId: id,
                chunkCount: memoryRows.length,
              });
            }
          } catch (error) {
            logger.warn("chat.memory.retrieve_failed", {
              chatId: id,
              error,
            });
          }
        }

        // Counts consecutive MCP tool errors in this request; two in a row
        // abort the stream with a user-visible notice so the model cannot
        // loop until the context window fills.
        let mcpToolErrorCount = 0;
        logger.info("chat.litellm.request", {
          chatId: id,
          messageCount: modelMessages.length,
          model: chatModel,
          modelMessagesTokensHint: JSON.stringify(modelMessages).length,
          runId,
        });
        if (forceDurableDelegation) {
          // D3 fire-and-reply: submit the durable task and return the turn
          // promptly instead of holding this response open for the whole
          // (potentially multi-hour) poll loop. The route's maxDuration
          // (~31 min) always tore long tasks' responses down mid-flight;
          // liveness now lives in the browser-owned channel:
          // GET /api/tasks/progress?chatId=... polled by the delegation
          // card (see hooks/use-durable-task-progress.ts). The task result
          // is persisted into the chat when it settles so a later turn can
          // still read what happened.
          const durableRequest = latestUserText.slice("/durable".length).trim();
          const runIdForTask = crypto.randomUUID();
          const execution = callAgentFrameworkPlatformTask(
            durableRequest,
            id,
            session.user.id,
            runIdForTask,
            undefined,
            (update) => {
              dataStream.write({
                data: {
                  elapsedS: update.elapsedS,
                  history: update.history,
                  iteration: update.iteration,
                  maxIterations: update.maxIterations,
                  message: update.message,
                  modelId: chatModel,
                  modelName,
                  phase: "thinking",
                },
                transient: true,
                type: "data-waiting-status",
              });
            }
          );
          // Fire-and-reply registration: the card's in-stream status
          // continues while this response is open; after it closes (or the
          // page refreshes) the browser polls /api/tasks/progress against
          // this registration instead. If a task for this chat is already
          // registered, fall back to the old blocking behavior (hold this
          // response open with the in-stream status writes) rather than
          // losing one of the two tasks' visibility -- the registry holds
          // one slot per chat.
          const registered = registerDurableTask(
            id,
            `durable-${runIdForTask}`,
            execution,
            (snapshot) => {
              if (snapshot.message) {
                dataStream.write({
                  data: {
                    message: snapshot.message,
                    modelId: chatModel,
                    modelName,
                    phase: "thinking",
                  },
                  transient: true,
                  type: "data-waiting-status",
                });
              }
            }
          );
          if (!registered) {
            const text = await execution;
            dataStream.write({
              data: { model: chatModel, modelName },
              type: "data-model-attribution",
            });
            const textId = generateId();
            dataStream.write({ id: textId, type: "text-start" });
            dataStream.write({ delta: text, id: textId, type: "text-delta" });
            dataStream.write({ id: textId, type: "text-end" });
            if (titlePromise) {
              try {
                const title = await titlePromise;
                dataStream.write({ data: title, type: "data-chat-title" });
                updateChatTitleById({ chatId: id, title });
              } catch {
                /* non-fatal */
              }
            }
            return;
          }
          // Persist the final report when the task settles so the outcome
          // survives the stream regardless of how long the task ran.
          void execution
            .then((text) =>
              saveMessages({
                messages: [
                  {
                    attachments: [],
                    chatId: id,
                    createdAt: new Date(),
                    id: generateId(),
                    parts: [{ text, type: "text" }],
                    role: "assistant",
                  },
                ],
              })
            )
            .catch((error) => {
              logger.error("chat.durable.persist_failed", {
                chatId: id,
                error,
                runId: runIdForTask,
              });
            });
          dataStream.write({
            data: { model: chatModel, modelName },
            type: "data-model-attribution",
          });
          const textId = generateId();
          dataStream.write({ id: textId, type: "text-start" });
          dataStream.write({
            delta:
              "Durable task submitted. It is now running in the background and will outlive this response: watch the live card above for progress, and the final report will be saved to this chat when the task finishes.",
            id: textId,
            type: "text-delta",
          });
          dataStream.write({ id: textId, type: "text-end" });
          if (titlePromise) {
            try {
              const title = await titlePromise;
              dataStream.write({ data: title, type: "data-chat-title" });
              updateChatTitleById({ chatId: id, title });
            } catch {
              /* non-fatal */
            }
          }
          return;
        }
        const chatSpan = trace.getTracer("chatbot").startSpan("chat.turn", {
          attributes: {
            "chat.id": id,
            "chat.route": forceDurableDelegation ? "maf" : "direct",
            "enduser.id": session.user.id,
            "gen_ai.request.model": chatModel,
            "run.id": runId,
          },
        });
        let chatSpanEnded = false;
        const endChatSpan = (error?: unknown) => {
          if (chatSpanEnded) {
            return;
          }
          chatSpanEnded = true;
          if (error) {
            chatSpan.recordException(
              error instanceof Error ? error : new Error(String(error))
            );
            chatSpan.setStatus({ code: SpanStatusCode.ERROR });
          } else {
            chatSpan.setStatus({ code: SpanStatusCode.OK });
          }
          chatSpan.end();
        };
        const modelResult = context.with(
          trace.setSpan(context.active(), chatSpan),
          () => streamText({
          activeTools: forceDurableDelegation
            ? ["delegateToAgentFramework"]
            : supportsTools
            ? [
                "getWeather",
                "createDocument",
                "editDocument",
                "updateDocument",
                "requestSuggestions",
                "delegateToAgentFramework",
              ]
            : [],
          instructions: `${systemPrompt({ requestHints, supportsTools })}${
            memoryContext ? `\n\n${memoryContext}` : ""
          }${
            forceDurableDelegation
              ? "\n\nThe operator explicitly requested durable execution. Call delegateToAgentFramework exactly once. Pass the complete text after the /durable prefix as the request, without adding capabilities or work not requested."
              : ""
          }`,
          messages: modelMessages,
          model: getLanguageModel(chatModel),
          toolChoice: forceDurableDelegation
            ? { type: "tool", toolName: "delegateToAgentFramework" }
            : "auto",
          onAbort() {
            stopWaitingStatus();
            endChatSpan(new Error("Chat stream aborted."));
            logger.warn("chat.stream.abort", {
              chatId: id,
              durationMs: Date.now() - startedAt,
              model: chatModel,
            });
          },
          onChunk({ chunk }) {
            if (isModelStreamActivity(chunk)) {
              markModelActive();
            }
            logger.debug("chat.stream.chunk", {
              chatId: id,
              chunkType: chunk.type,
              durationMs: Date.now() - startedAt,
              model: chatModel,
            });
          },
          onEnd() {
            stopWaitingStatus();
            endChatSpan();
            logger.info("chat.stream.end", {
              chatId: id,
              durationMs: Date.now() - startedAt,
              model: chatModel,
              runId,
            });
          },
          onError(error) {
            stopWaitingStatus();
            endChatSpan(error);
            logger.error("chat.stream.error", {
              chatId: id,
              durationMs: Date.now() - startedAt,
              error,
              model: chatModel,
            });
          },
          onStepFinish(step) {
            const toolCalls = step.toolCalls;
            if (toolCalls && toolCalls.length > 0) {
              for (const tc of toolCalls) {
                const matchingResult = step.toolResults?.find(
                  (tr) => tr.toolCallId === tc.toolCallId
                );
                const outputStr =
                  matchingResult && "output" in matchingResult
                    ? JSON.stringify(
                        (matchingResult as { output: unknown }).output
                      )
                    : JSON.stringify(matchingResult ?? "");
                const resultPreview = outputStr.slice(0, 300) || "no result";
                // Detect MCP tool errors: the SDK surfaces them as tool-error
                // content parts when the execute function throws.
                const mcpErrorInContent = (step.content ?? []).some(
                  (part) =>
                    part.type === "tool-error" &&
                    part.toolCallId === tc.toolCallId
                );
                if (mcpErrorInContent) {
                  mcpToolErrorCount += 1;
                  logger.warn("chat.tool.mcp_error", {
                    chatId: id,
                    consecutiveErrors: mcpToolErrorCount,
                    model: chatModel,
                    toolCallId: tc.toolCallId,
                    toolName: tc.toolName,
                    toolResult: resultPreview,
                  });
                  if (mcpToolErrorCount === 1) {
                    dataStream.write({
                      data: {
                        message:
                          "A filesystem tool call failed. If it repeats, the run will stop and explain.",
                        modelId: chatModel,
                        modelName,
                        phase: "waiting",
                      },
                      type: "data-waiting-status",
                    });
                  }
                  if (mcpToolErrorCount >= 2) {
                    logger.error("chat.tool.mcp_error_loop", {
                      chatId: id,
                      errorCount: mcpToolErrorCount,
                      model: chatModel,
                    });
                    dataStream.write({
                      data: {
                        message:
                          "Stopping: filesystem tool calls keep failing. Check the MCP server connection or try a different model.",
                        modelId: chatModel,
                        modelName,
                        phase: "waiting",
                      },
                      type: "data-waiting-status",
                    });
                  }
                } else {
                  mcpToolErrorCount = 0;
                }
                logger.info("chat.tool.call", {
                  chatId: id,
                  durationMs: Date.now() - startedAt,
                  model: chatModel,
                  runId,
                  toolArgs: JSON.stringify(tc.input).slice(0, 200),
                  toolCallId: tc.toolCallId,
                  toolName: tc.toolName,
                  toolResult: resultPreview,
                });
              }
            }
          },
          providerOptions: {
            ...(modelConfig?.gatewayOrder && {
              gateway: { order: modelConfig.gatewayOrder },
            }),
            ...(modelConfig?.reasoningEffort && {
              openai: { reasoningEffort: modelConfig.reasoningEffort },
            }),
          },
          stopWhen: [isStepCount(5)],
          telemetry: {
            functionId: "stream-text",
            isEnabled: isProductionEnvironment,
          },
          tools,
          })
        );

        dataStream.merge(
          toUIMessageStream({
            messageMetadata: createMessageMetadataHandler({
              modelId: chatModel,
              modelName,
            }),
            sendReasoning: isReasoningModel,
            stream: modelResult.stream,
          })
        );

        if (titlePromise) {
          try {
            const title = await titlePromise;
            dataStream.write({ data: title, type: "data-chat-title" });
            updateChatTitleById({ chatId: id, title });
          } catch {
            /* non-fatal */
          }
        }
      },
      generateId: generateUUID,
      onEnd: async ({ messages: finishedMessages }) => {
        logger.info("chat.response.end", {
          chatId: id,
          durationMs: Date.now() - startedAt,
          messageCount: finishedMessages.length,
          runId,
        });

        if (isToolApprovalFlow) {
          await Promise.all(
            finishedMessages.map(async (finishedMsg) => {
              const existingMsg = uiMessages.find(
                (m) => m.id === finishedMsg.id
              );
              if (existingMsg) {
                await updateMessage({
                  id: finishedMsg.id,
                  parts: persistMessageParts(finishedMsg),
                });
                return;
              }

              await saveMessages({
                messages: [
                  {
                    attachments: [],
                    chatId: id,
                    createdAt: new Date(),
                    id: finishedMsg.id,
                    parts: persistMessageParts(finishedMsg),
                    role: finishedMsg.role,
                  },
                ],
              });
            })
          );
        } else if (finishedMessages.length > 0) {
          await saveMessages({
            messages: finishedMessages.map((currentMessage) => ({
              attachments: [],
              chatId: id,
              createdAt: new Date(),
              id: currentMessage.id,
              parts: persistMessageParts(currentMessage),
              role: currentMessage.role,
            })),
          });
        }
        logger.info("chat.response.persisted", {
          chatId: id,
          durationMs: Date.now() - startedAt,
          messageIds: finishedMessages.map((m) => m.id),
          messageCount: finishedMessages.length,
          roleSummary: finishedMessages
            .map((m) => m.role)
            .reduce<Record<string, number>>((acc, role) => {
              acc[role] = (acc[role] ?? 0) + 1;
              return acc;
            }, {}),
        });

        // Store large text and tool-output content as chat memory for
        // later retrieval. Failures are non-fatal; the chat still works.
        try {
          for (const currentMessage of finishedMessages) {
            const persistableParts = currentMessage.parts.filter(
              (part) =>
                (part.type === "text" && part.text.length >= 2000) ||
                (part.type === "dynamic-tool" &&
                  part.state === "output-available" &&
                  part.output != null &&
                  String(part.output).length >= 2000)
            );
            for (const part of persistableParts) {
              const content =
                part.type === "text"
                  ? part.text
                  : String((part as { output?: unknown }).output ?? "");
              await storeChatMemory({
                chatId: id,
                content,
                metadata: { partType: part.type },
                sourceMessageId: currentMessage.id,
                userId: session.user.id,
              });
            }
          }
        } catch (error) {
          logger.warn("chat.memory.store_failed", {
            chatId: id,
            error,
          });
        }
      },
      onError: (error) => {
        const userMessage = formatStreamError(error);
        logger.error("chat.response.error", {
          chatId: id,
          durationMs: Date.now() - startedAt,
          error,
          userMessage,
        });
        return userMessage;
      },
      originalMessages: isToolApprovalFlow ? uiMessages : undefined,
    });

    return createUIMessageStreamResponse({
      async consumeSseStream({ stream: sseStream }) {
        logger.info("chat.response.stream_started", {
          chatId: id,
          durationMs: Date.now() - startedAt,
          resumable: Boolean(process.env.REDIS_URL),
        });
        if (!process.env.REDIS_URL) {
          // Keep a second consumer alive so an expensive tool call can finish
          // and createUIMessageStream.onEnd can persist its result even when
          // the browser navigates away or refreshes during generation.
          await sseStream.pipeTo(new WritableStream());
          return;
        }
        try {
          const streamContext = getStreamContext();
          if (streamContext) {
            const streamId = generateId();
            await createStreamId({ chatId: id, streamId });
            await streamContext.createNewResumableStream(
              streamId,
              () => sseStream
            );
            return;
          }
          await sseStream.pipeTo(new WritableStream());
        } catch (error) {
          logger.warn("chat.stream.persistence_consumer_error", {
            chatId: id,
            error,
          });
          if (!sseStream.locked) {
            await sseStream.pipeTo(new WritableStream());
          }
        }
      },
      stream,
    });
  } catch (error) {
    const vercelId = request.headers.get("x-vercel-id");

    if (error instanceof ChatbotError) {
      logger.warn("chat.post.chatbot_error", {
        durationMs: Date.now() - startedAt,
        error,
      });
      return error.toResponse();
    }

    if (
      error instanceof Error &&
      error.message?.includes(
        "AI Gateway requires a valid credit card on file to service requests"
      )
    ) {
      return new ChatbotError("bad_request:activate_gateway").toResponse();
    }

    logger.error("chat.post.unhandled_error", {
      durationMs: Date.now() - startedAt,
      error,
      vercelId,
    });
    return new ChatbotError("offline:chat").toResponse();
  }
}

export async function DELETE(request: Request) {
  const { searchParams } = new URL(request.url);
  const id = searchParams.get("id");

  if (!id) {
    return new ChatbotError("bad_request:api").toResponse();
  }

  const session = await auth();

  if (!session?.user) {
    return new ChatbotError("unauthorized:chat").toResponse();
  }

  const chat = await getChatById({ id });

  if (chat?.userId !== session.user.id) {
    return new ChatbotError("forbidden:chat").toResponse();
  }

  const deletedChat = await deleteChatById({ id });

  return Response.json(deletedChat, { status: 200 });
}
