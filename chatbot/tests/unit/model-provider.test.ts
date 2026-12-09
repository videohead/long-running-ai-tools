import assert from "node:assert/strict";
import test from "node:test";
import { getModelProvider } from "../../lib/ai/models";

test("groups bare local deployments with their own first segment", () => {
  assert.equal(getModelProvider("local/qwen3.8-27b-nvfp4"), "local");
});

test("keeps NVIDIA's hosted Qwen deployment in the NVIDIA group", () => {
  assert.equal(getModelProvider("nvidia/qwen/qwen3.8-flash-next"), "nvidia");
});
