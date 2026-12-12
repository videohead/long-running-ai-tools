import { readFile } from "node:fs/promises";

const baseUrl = (
  process.env.LITELLM_BASE_URL ?? "http://127.0.0.1:4200/v1"
).replace(/\/$/, "");
const apiKey = process.env.LITELLM_API_KEY ?? "";
const configuredModel =
  process.env.NEXT_PUBLIC_DEFAULT_CHAT_MODEL ??
  "local/spark-qwen4-35b-a3b-basalt";

function log(event, details = {}) {
  console.error(
    JSON.stringify({
      event,
      level: event.endsWith("failed") ? "warn" : "info",
      service: "chatbot",
      timestamp: new Date().toISOString(),
      ...details,
    })
  );
}

async function request(path, init = {}, timeoutMs = 15_000) {
  return fetch(`${baseUrl}${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
      ...init.headers,
    },
    signal: AbortSignal.timeout(timeoutMs),
  });
}

function modelCost(modelInfo) {
  const info = modelInfo?.model_info ?? {};
  const params = modelInfo?.litellm_params ?? {};
  const inputCost = info.input_cost_per_token ?? params.input_cost_per_token;
  const outputCost = info.output_cost_per_token ?? params.output_cost_per_token;
  if (typeof inputCost !== "number" || typeof outputCost !== "number") {
    return Number.POSITIVE_INFINITY;
  }
  return inputCost + outputCost;
}

async function resolveDefaultModel() {
  try {
    const response = await request("/models");
    if (!response.ok) {
      throw new Error(`LiteLLM /models returned ${response.status}`);
    }
    const payload = await response.json();
    const modelIds = Array.isArray(payload.data)
      ? payload.data
          .map((model) => model?.id)
          .filter((id) => typeof id === "string" && id.length > 0)
      : [];
    if (modelIds.includes(configuredModel)) {
      log("startup.default_model.matched", { configuredModel });
      return configuredModel;
    }
    let costByModel = new Map();
    try {
      const modelInfoResponse = await request("/../model/info");
      if (!modelInfoResponse.ok) {
        throw new Error(`LiteLLM /model/info returned ${modelInfoResponse.status}`);
      }
      const modelInfoPayload = await modelInfoResponse.json();
      costByModel = new Map(
        (modelInfoPayload.data ?? []).map((model) => [
          model.model_name,
          modelCost(model),
        ])
      );
    } catch (error) {
      log("startup.model_costs.failed", {
        error: error instanceof Error ? error.message : String(error),
      });
    }
    let catalogChatModels = [];
    try {
      const catalog = JSON.parse(await readFile("/app/model-catalog.json", "utf8"));
      catalogChatModels = catalog.models
        .filter((model) => model.chatSupported === true)
        .map((model) => model.id);
    } catch (error) {
      log("startup.model_catalog.failed", {
        error: error instanceof Error ? error.message : String(error),
      });
    }
    const fallbackCandidates = catalogChatModels
      .filter((model, index, models) => models.indexOf(model) === index)
      .filter((model) => modelIds.includes(model))
      .sort((left, right) => {
        const costDifference =
          (costByModel.get(left) ?? Number.POSITIVE_INFINITY) -
          (costByModel.get(right) ?? Number.POSITIVE_INFINITY);
        return Number.isNaN(costDifference) ? 0 : costDifference;
      });
    const fallbackModel = fallbackCandidates[0];
    if (fallbackModel) {
      log("startup.default_model.reconciled", {
        configuredModel,
        estimatedCostPerToken:
          costByModel.get(fallbackModel) ?? "unknown",
        resolvedModel: fallbackModel,
      });
      return fallbackModel;
    }
    throw new Error("LiteLLM advertises no model marked chat-capable in the catalog");
  } catch (error) {
    log("startup.default_model.failed", {
      configuredModel,
      error: error instanceof Error ? error.message : String(error),
    });
    return configuredModel;
  }
}

process.stdout.write(await resolveDefaultModel());