import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { customProvider } from "ai";
import { isTestEnvironment } from "../constants";
import { DEFAULT_CHAT_MODEL } from "./models";

const LITELLM_BASE_URL =
  process.env.LITELLM_BASE_URL ?? "http://litellm:4000/v1";
const LITELLM_API_KEY = process.env.LITELLM_API_KEY ?? "not-needed";
const LITELLM_MCP_SERVER = process.env.LITELLM_MCP_SERVER ?? "";
const LITELLM_MCP_TOOL_PREFIX = `${LITELLM_MCP_SERVER}-`;
const TOOL_CHOICE_COMPAT_MODELS = new Set(["azure/openai/gpt-5.4"]);
const QWEN_LITELLM_BASE_URL =
  process.env.QWEN_LITELLM_BASE_URL ?? "http://10.0.0.250:4000/v1";
const QWEN_LITELLM_API_KEY =
  process.env.QWEN_LITELLM_API_KEY ?? "not-needed";

function prepareApplicationTools(
  args: Record<string, any>
): Record<string, any> {
  if (!Array.isArray(args.tools)) {
    return args;
  }
  const tools = Array.isArray(args.tools) ? args.tools : [];

  // Host tools belong to the harness. Never expose gateway tools that the
  // SDK cannot execute, including when activeTools disables every app tool.
  const appTools = tools.filter(
    (tool: Record<string, any>) =>
      tool?.type !== "mcp" &&
      !(
        tool?.type === "function" &&
        typeof tool.function?.name === "string" &&
        tool.function.name.startsWith(LITELLM_MCP_TOOL_PREFIX)
      )
  );

  return { ...args, tools: appTools };
}

function prepareLitellmRequestBody(args: Record<string, any>) {
  const body = prepareApplicationTools(args);

  // LiteLLM's Azure model metadata can reject tool_choice before forwarding
  // the request even though this deployment accepts OpenAI-compatible tools.
  // Its per-request override keeps the exception scoped to the affected model.
  if (
    TOOL_CHOICE_COMPAT_MODELS.has(String(body.model ?? "")) &&
    body.tool_choice !== undefined
  ) {
    const existingAllowedParams = Array.isArray(body.allowed_openai_params)
      ? body.allowed_openai_params.filter(
          (parameter): parameter is string => typeof parameter === "string"
        )
      : [];

    return {
      ...body,
      allowed_openai_params: Array.from(
        new Set([...existingAllowedParams, "tool_choice"])
      ),
    };
  }

  return body;
}

// A single OpenAI-compatible provider pointed at the LiteLLM proxy. LiteLLM
// owns the model pool, routing, and cost accounting; the chatbot just asks it
// for a named model.
const litellm = createOpenAICompatible({
  apiKey: LITELLM_API_KEY,
  baseURL: LITELLM_BASE_URL,
  name: "litellm",
  transformRequestBody: prepareLitellmRequestBody,
});

// Qwen model provider pointed at the additional LiteLLM instance at 10.0.0.250
const qwen = createOpenAICompatible({
  apiKey: QWEN_LITELLM_API_KEY,
  baseURL: QWEN_LITELLM_BASE_URL,
  name: "qwen",
  transformRequestBody: prepareLitellmRequestBody,
});

export const myProvider = isTestEnvironment
  ? (() => {
      const {
        chatModel,
        titleModel: mockTitleModel,
      } = require("./models.mock");
      return customProvider({
        languageModels: {
          "chat-model": chatModel,
          "title-model": mockTitleModel,
        },
      });
    })()
  : null;

export function getLanguageModel(modelId: string) {
  if (isTestEnvironment && myProvider) {
    return myProvider.languageModel(modelId);
  }

  return litellm.chatModel(modelId);
}

export function getQwenModel(modelId: string) {
  return qwen.chatModel(modelId);
}

export function getTitleModel() {
  if (isTestEnvironment && myProvider) {
    return myProvider.languageModel("title-model");
  }
  return litellm.chatModel(DEFAULT_CHAT_MODEL);
}
