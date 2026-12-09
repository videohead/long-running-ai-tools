import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { collectSystemHealth } from "../../lib/system-health";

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
  const fetchMock = mock.method(globalThis, "fetch", async () => {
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