// Client-safe model metadata.
//
// The live model list, capabilities, and availability are discovered at
// runtime from the LiteLLM proxy (see ./litellm.ts, which is server-only).
// This module only holds shared types. The default model is determined by
// the NEXT_PUBLIC_DEFAULT_CHAT_MODEL environment variable at runtime.

export const DEFAULT_CHAT_MODEL =
  process.env.NEXT_PUBLIC_DEFAULT_CHAT_MODEL ??
  "local/spark-qwen4-35b-a3b-basalt";

const RETIRED_MODEL_ALIASES = new Set([
  "local/spark-qwen4-35b-a3b-nvfp4-dflash2",
  "local/spark-qwen3.8-flash-next",
  "local/spark-qwen3.8-27b",
  "local/qwen3.8-27b-nvfp4",
  "nvidia/qwen/qwen3.8-27b",
]);

const MODEL_PROVIDER_OVERRIDES: Record<string, string> = {};

export function getModelProvider(modelId: string): string {
  return (
    (MODEL_PROVIDER_OVERRIDES[modelId] ?? modelId.split("/")[0]) || "model"
  );
}

export function modelSwitchPrompt(
  currentModelId: string,
  reason: string,
  suggestedModelId?: string
): string {
  const question = suggestedModelId && suggestedModelId !== currentModelId
    ? `Would you like to switch to ${suggestedModelId}?`
    : "Would you like to choose another available model?";
  return `${currentModelId}: ${reason} ${question} No model switch has been made. To approve, select the model in the model picker and resend your request. Any existing harness task may still be running; check its status before retrying host work.`;
}

export const titleModel = {
  description: "Fast model for title generation",
  gatewayOrder: [] as string[],
  id: DEFAULT_CHAT_MODEL,
  name: "Qwen 4 35B Basalt",
  provider: getModelProvider(DEFAULT_CHAT_MODEL),
};

export type ModelCapabilities = {
  tools: boolean;
  vision: boolean;
  reasoning: boolean;
};

export type ChatModel = {
  id: string;
  name: string;
  provider: string;
  description: string;
  gatewayOrder?: string[];
  reasoningEffort?: "none" | "minimal" | "low" | "medium" | "high";
};

export function resolveAvailableModelId(
  selectedModelId: string,
  availableModelIds: string[],
  defaultModelId = DEFAULT_CHAT_MODEL
): string {
  if (RETIRED_MODEL_ALIASES.has(selectedModelId)) {
    return defaultModelId;
  }
  if (availableModelIds.includes(selectedModelId)) {
    return selectedModelId;
  }
  return availableModelIds.includes(defaultModelId)
    ? defaultModelId
    : selectedModelId;
}

// Minimal static fallback so the model selector has something to show before
// the live LiteLLM list is fetched from /api/models. The authoritative list
// always comes from LiteLLM at runtime.
export const chatModels: ChatModel[] = [
  {
    description: "Qwen 4 35B A3B served by Basalt through LiteLLM",
    id: DEFAULT_CHAT_MODEL,
    name: "Qwen 4 35B A3B Basalt",
    provider: getModelProvider(DEFAULT_CHAT_MODEL),
  },
];

export function getActiveModels(): ChatModel[] {
  return chatModels;
}
