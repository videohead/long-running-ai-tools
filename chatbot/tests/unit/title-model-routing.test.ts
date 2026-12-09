import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { DEFAULT_CHAT_MODEL } from "../../lib/ai/models";
import { generateTitle } from "../../lib/ai/title";

test("title generation falls back locally rather than choosing a remote model", async () => {
  const requestedModels: string[] = [];
  const discoveryRequests: string[] = [];
  const fetchMock = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request, init?: RequestInit) => {
      if (String(url).endsWith("/models")) {
        discoveryRequests.push(String(url));
        return Promise.resolve(
          Response.json({ data: [{ id: "nvidia/qwen/qwen3.8-27b" }] })
        );
      }
      if (String(url).endsWith("/health")) {
        discoveryRequests.push(String(url));
        return Promise.resolve(Response.json({ unhealthy_endpoints: [] }));
      }
      requestedModels.push(JSON.parse(String(init?.body)).model);
      return Promise.resolve(
        Response.json(
          { error: { message: "Backend unavailable" } },
          { status: 503 }
        )
      );
    }
  );
  try {
    const title = await generateTitle({
      id: "test-message",
      parts: [{ text: "Generate a title", type: "text" }],
      role: "user",
    });
    assert.equal(title, "Title");
    assert.ok(requestedModels.length > 0);
    assert.ok(requestedModels.every((model) => model === DEFAULT_CHAT_MODEL));
    assert.deepEqual(discoveryRequests, []);
  } finally {
    fetchMock.mock.restore();
  }
});

test("title generation returns a successful response from the default model", async () => {
  const requestedModels: string[] = [];
  const fetchMock = mock.method(
    globalThis,
    "fetch",
    (_url: string | URL | Request, init?: RequestInit) => {
      requestedModels.push(JSON.parse(String(init?.body)).model);
      return Promise.resolve(
        Response.json({
          choices: [
            {
              finish_reason: "stop",
              index: 0,
              message: { content: "A Short Title", role: "assistant" },
            },
          ],
          id: "test-completion",
          model: DEFAULT_CHAT_MODEL,
          object: "chat.completion",
        })
      );
    }
  );
  try {
    const title = await generateTitle({
      id: "test-message",
      parts: [{ text: "Generate a title", type: "text" }],
      role: "user",
    });
    assert.equal(title, "A Short Title");
    assert.deepEqual(requestedModels, [DEFAULT_CHAT_MODEL]);
  } finally {
    fetchMock.mock.restore();
  }
});
