import assert from "node:assert/strict";
import { mock, test } from "node:test";
import {
  collectLiteLLMUsage,
  collectSystemHealth,
} from "../../lib/system-health";

test("classifies successful health endpoints", async () => {
  const fetchMock = mock.method(globalThis, "fetch", async () =>
    Response.json({ status: "ok" })
  );
  try {
    const [result] = await collectSystemHealth([
      { name: "Example", url: "http://example/health" },
    ]);
    assert.equal(result.status, "healthy");
    assert.equal(result.detail, "ok");
  } finally {
    fetchMock.mock.restore();
  }
});

test("classifies unreachable health endpoints", async () => {
  const fetchMock = mock.method(globalThis, "fetch", () => {
    throw new Error("connection refused");
  });
  try {
    const [result] = await collectSystemHealth([
      { name: "Example", url: "http://example/health" },
    ]);
    assert.equal(result.status, "unreachable");
    assert.match(result.detail, /connection refused/);
  } finally {
    fetchMock.mock.restore();
  }
});

test("maps sanitized LiteLLM usage into health view data", async () => {
  const fetchMock = mock.method(globalThis, "fetch", async () =>
    Response.json({
      data: [
        {
          completion_tokens: 250,
          endTime: "2026-12-11T15:59:00Z",
          metadata: { user_api_key_alias: "chatbot" },
          model: "remote/model",
          prompt_tokens: 1000,
          spend: 0.25,
          total_tokens: 1250,
        },
        {
          completion_tokens: 50,
          endTime: "2026-12-11T16:00:00Z",
          metadata: { user_api_key_alias: "chatbot" },
          model: "remote/model",
          prompt_tokens: 200,
          spend: 0.05,
          total_tokens: 250,
        },
      ],
      page: 1,
      total: 2,
      total_pages: 1,
    })
  );
  try {
    const result = await collectLiteLLMUsage(
      60,
      "http://litellm/v1",
      "test-key"
    );
    assert.equal(result.available, true);
    assert.equal(result.models[0].model, "remote/model");
    assert.equal(result.models[0].promptTokens, 1200);
    assert.equal(result.models[0].completionTokens, 300);
    assert.equal(result.models[0].requests, 2);
    assert.equal(result.platformTotals.totalTokens, 1500);
    assert.deepEqual(result.inFlight, []);
  } finally {
    fetchMock.mock.restore();
  }
});

test("keeps health available when LiteLLM usage is unavailable", async () => {
  const fetchMock = mock.method(globalThis, "fetch", () => {
    throw new Error("connection refused");
  });
  try {
    const result = await collectLiteLLMUsage();
    assert.equal(result.available, false);
    assert.deepEqual(result.models, []);
    assert.equal(result.platformTotals.totalTokens, 0);
  } finally {
    fetchMock.mock.restore();
  }
});
