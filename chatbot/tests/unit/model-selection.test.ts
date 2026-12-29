import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  DEFAULT_CHAT_MODEL,
  modelSwitchPrompt,
  resolveAvailableModelId,
} from "../../lib/ai/models";

test("both chat delegation paths forward the selected model", () => {
  const route = readFileSync("app/(chat)/api/chat/route.ts", "utf8");
  assert.match(route, /createAgentFrameworkTool\(\s*id,\s*chatModel,/);
  assert.match(
    route,
    /callAgentFrameworkPlatformTask\(\s*durableRequest,\s*id,\s*session\.user\.id,\s*runIdForTask,\s*chatModel,/
  );
});

test("durable reports use database-compatible message UUIDs", () => {
  const route = readFileSync("app/(chat)/api/chat/route.ts", "utf8");
  assert.match(route, /reportId: generateUUID\(\)/);
  assert.match(route, /saveDurableReport\(id, reference, text\)/);
});

test("model switches require an explicit picker selection and retry", () => {
  const prompt = modelSwitchPrompt("local/current", "Unavailable.", "remote/proposed");
  assert.match(prompt, /Would you like to switch to remote\/proposed/);
  assert.match(prompt, /No model switch has been made/);
  assert.match(prompt, /select the model in the model picker and resend/);
  assert.match(prompt, /existing harness task may still be running/);
  assert.match(modelSwitchPrompt("local/current", "Unavailable.", "local/current"), /choose another available model/);
});

test("chat route does not automatically adopt a suggested model", () => {
  const route = readFileSync("app/(chat)/api/chat/route.ts", "utf8");
  assert.match(route, /const chatModel = selectedChatModel/);
  assert.doesNotMatch(route, /chatModel = orchestrationModel|makeStream\(fallbackId\)|stall_failover/);
  assert.match(route, /abortSignal: modelAbortController.signal/);
  assert.doesNotMatch(route, /tokensUsed = reasoningChars|modelMessagesTokensHint/);
  assert.match(route, /contextChars: JSON.stringify\(modelMessages\).length/);
});

test("an unavailable default never switches to an available remote model", () => {
  assert.equal(
    resolveAvailableModelId(DEFAULT_CHAT_MODEL, ["remote/model"]),
    DEFAULT_CHAT_MODEL
  );
  assert.equal(
    resolveAvailableModelId(DEFAULT_CHAT_MODEL, []),
    DEFAULT_CHAT_MODEL
  );
});

test("an explicit remote selection is retained while available", () => {
  assert.equal(
    resolveAvailableModelId("remote/model", [
      DEFAULT_CHAT_MODEL,
      "remote/model",
    ]),
    "remote/model"
  );
});

test("a retired local Qwen selection is redirected to the configured default", () => {
  for (const retiredId of [
    "local/spark-qwen4-35b-a3b-nvfp4-dflash2",
    "local/spark-qwen3.8-flash-next",
    "local/spark-qwen3.8-27b",
    "local/qwen3.8-27b-nvfp4",
    "nvidia/qwen/qwen3.8-27b",
  ]) {
    assert.equal(
      resolveAvailableModelId(retiredId, [retiredId, DEFAULT_CHAT_MODEL]),
      DEFAULT_CHAT_MODEL
    );
  }
});

test("an unavailable selection falls back only to the configured default", () => {
  assert.equal(
    resolveAvailableModelId("missing/model", [
      "remote/model",
      DEFAULT_CHAT_MODEL,
    ]),
    DEFAULT_CHAT_MODEL
  );
  assert.equal(
    resolveAvailableModelId("missing/model", ["remote/model"]),
    "missing/model"
  );
});

test("a runtime-selected default replaces a stale unavailable selection", () => {
  assert.equal(
    resolveAvailableModelId(
      "missing/model",
      ["remote/working-model"],
      "remote/working-model"
    ),
    "remote/working-model"
  );
});
