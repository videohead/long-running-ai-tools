import type { InferUITool, UIMessage } from "ai";
import { z } from "zod";
import type { ArtifactKind } from "@/components/chat/artifact";
import type { createDocument } from "./ai/tools/create-document";
import type { createAgentFrameworkTool } from "./ai/tools/delegate-agent-framework";
import type { getWeather } from "./ai/tools/get-weather";
import type { requestSuggestions } from "./ai/tools/request-suggestions";
import type { updateDocument } from "./ai/tools/update-document";
import type { Suggestion } from "./db/schema";
import type { TaskStatus } from "./task-status";

export const messageMetadataSchema = z.object({
  createdAt: z.string(),
  model: z.string().optional(),
  modelName: z.string().optional(),
});

export type MessageMetadata = z.infer<typeof messageMetadataSchema>;

type weatherTool = InferUITool<typeof getWeather>;
type createDocumentTool = InferUITool<ReturnType<typeof createDocument>>;
type delegateToAgentFrameworkTool = InferUITool<
  ReturnType<typeof createAgentFrameworkTool>
>;
type updateDocumentTool = InferUITool<ReturnType<typeof updateDocument>>;
type requestSuggestionsTool = InferUITool<
  ReturnType<typeof requestSuggestions>
>;
export type ChatTools = {
  delegateToAgentFramework: delegateToAgentFrameworkTool;
  getWeather: weatherTool;
  createDocument: createDocumentTool;
  updateDocument: updateDocumentTool;
  requestSuggestions: requestSuggestionsTool;
};

export type WaitingStatusData = {
  phase: "waiting" | "still-waiting" | "health" | "thinking";
  message: string;
  modelId: string;
  modelName: string;
  // Populated only for Agent Framework delegations: a short, timestamped log
  // of distinct events so far (oldest first), plus the harness's own notion
  // of loop position. Lets the UI show a turn-by-turn timeline instead of a
  // single line that silently mutates every poll.
  history?: string[];
  iteration?: number;
  maxIterations?: number;
  elapsedS?: number;
  // Seconds since the last NEW harness event, when the caller can compute it.
  // Lets the card label a quiet-but-alive run ("no new output for 4m") instead
  // of leaving it visually identical to a hang. Absent for plain-chat waiting
  // status and for the direct /chat path, which cannot measure it.
  silentSinceS?: number;
  // Live decode rate from the local model runner (Basalt /status): set while
  // the runner is actively generating, so a long quiet stretch reads as
  // "model is generating at N tok/s" instead of a suspected stall. Absent
  // for remote models, idle runners, and the direct /chat path.
  runnerTokensPerS?: number;
  runnerBusy?: boolean;
  // Identity of the specific delegation this status belongs to (its tool-call
  // id). Without it, concurrent delegations overwrite one shared global slot
  // and several running agents render as a single changing line. Plain-chat
  // waiting status leaves this undefined; only delegation cards key on it.
  delegationId?: string;
  // What the run actually DID (tool calls per step, failures) plus model
  // usage mirrors, for durable delegations. The card renders a metrics
  // strip from these; absent for plain-chat waiting status and for the
  // direct /chat path, which has no equivalent data.
  toolActivity?: Array<{ error: boolean; step: number; tool: string }>;
  modelCalls?: number;
  tokensUsed?: number;
  // The generator's live narration: streamed text fragments of the running
  // step, rendered by the delegation card as an incrementally-updating
  // transcript (the "thinking out loud" stream the durable path lacked).
  narration?: string[];
};

export type CustomUIDataTypes = {
  "task-status": { status: TaskStatus };
  "model-attribution": { model: string; modelName: string };
  textDelta: string;
  imageDelta: string;
  sheetDelta: string;
  codeDelta: string;
  suggestion: Suggestion;
  appendMessage: string;
  id: string;
  title: string;
  kind: ArtifactKind;
  clear: null;
  finish: null;
  "chat-title": string;
  "waiting-status": WaitingStatusData;
};

export type ChatMessage = UIMessage<
  MessageMetadata,
  CustomUIDataTypes,
  ChatTools
>;

export type Attachment = {
  name: string;
  url: string;
  contentType: string;
};
