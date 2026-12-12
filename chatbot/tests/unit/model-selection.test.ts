import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_CHAT_MODEL,
  resolveAvailableModelId,
} from "../../lib/ai/models";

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
