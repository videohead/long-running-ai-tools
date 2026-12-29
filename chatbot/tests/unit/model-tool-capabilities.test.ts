import assert from "node:assert/strict";
import { mock, test } from "node:test";
import {
  getCapabilities,
  getLitellmModels,
  getToolOrchestrationModelId,
} from "../../lib/ai/litellm";
import { systemPrompt } from "../../lib/ai/prompts";

test("enables verified local Qwen 4 function calls", async () => {
  const fetch = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request) =>
      Promise.resolve(
        Response.json(
          String(url).endsWith("/models")
            ? {
                data: [
                  { id: "nvidia/qwen/qwen3.8-flash-next" },
                  { id: "local/spark-qwen4-35b-a3b-nvfp4-dflash2" },
                  { id: "lan/spark-qwen4-35b-a3b-nvfp4" },
                  { id: "local/spark-qwen3.8-27b" },
                  { id: "unknown/model" },
                ],
              }
            : { unhealthy_endpoints: [] }
        )
      )
  );
  try {
    const capabilities = await getCapabilities();
    assert.deepEqual(capabilities["nvidia/qwen/qwen3.8-flash-next"], {
      reasoning: true,
      tools: true,
      vision: false,
    });
    const models = await getLitellmModels();
    assert.equal(
      models.find(
        (model) =>
          model.id === "local/spark-qwen4-35b-a3b-nvfp4-dflash2"
      )
        ?.name,
      "Qwen 4 35B A3B DFlash2 (this Spark)"
    );
    assert.equal(
      models.find((model) => model.id === "local/spark-qwen3.8-27b")?.name,
      "Qwen 3.8 27B (this Spark)"
    );
    assert.equal(
      models.find((model) => model.id === "lan/spark-qwen4-35b-a3b-nvfp4")
        ?.name,
      "Qwen 4 35B A3B (LAN Spark)"
    );
    assert.deepEqual(capabilities["lan/spark-qwen4-35b-a3b-nvfp4"], {
      reasoning: false,
      tools: true,
      vision: false,
    });
    assert.equal(
      models.some((model) => model.id === "unknown/model"),
      false
    );
    assert.equal(
      capabilities["local/spark-qwen4-35b-a3b-nvfp4-dflash2"]?.tools,
      true
    );
    assert.equal(capabilities["local/spark-qwen3.8-27b"]?.tools, true);
  } finally {
    fetch.mock.restore();
  }
});

test("tool-disabled models are not instructed to use unavailable tools", () => {
  const prompt = systemPrompt({
    requestHints: {
      city: undefined,
      country: undefined,
      latitude: undefined,
      longitude: undefined,
    },
    supportsTools: false,
  });
  assert.match(prompt, /no active tools/);
  assert.match(prompt, /Do not call tools/);
  assert.match(prompt, /Explicit user approval is required/);
  assert.match(prompt, /select the model in the model picker/);
  assert.doesNotMatch(prompt, /delegateToAgentFramework|call execute_command/);
});

test("tool-disabled selections use an available tool-capable model", async () => {
  assert.equal(
    await getToolOrchestrationModelId("unknown/tool-disabled-model"),
    "nvidia/qwen/qwen3.8-flash-next"
  );
});
