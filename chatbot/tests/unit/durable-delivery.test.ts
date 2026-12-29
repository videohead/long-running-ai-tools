import assert from "node:assert/strict";
import test from "node:test";
import { durableReportParts, recoverDurableState } from "../../lib/ai/durable-delivery";

const reference = { runId: "a1576849-3542-44ba-a714-637e32b43cc2", reportId: "a1576849-3542-44ba-a714-637e32b43cc3", model: "chosen/model" };
const state = { session_id: "chat", correlation_id: reference.runId, status: "executing" };
test("recovery observes existing work without claiming completion", () => {
  const recovered = recoverDurableState(state, "chat", reference);
  assert.equal(recovered.report, null);
  assert.equal(recovered.snapshot.terminal, false);
});
test("recovery rejects another run or chat", () => {
  assert.throws(() => recoverDurableState({ ...state, correlation_id: "other" }, "chat", reference));
  assert.throws(() => recoverDurableState(state, "other", reference));
});
test("partial results and actual model attribution survive recovery", () => {
  const recovered = recoverDurableState({ ...state, status: "partial", verdict: "PARTIAL", response: "Missing test evidence", model: "chosen/model" }, "chat", reference);
  assert.equal(recovered.snapshot.taskStatus, "partial");
  assert.match(recovered.report ?? "", /verdict: PARTIAL/);
  const parts = durableReportParts(recovered.report!, recovered.model);
  assert.equal(parts[1].data?.status, "partial");
  assert.equal(parts[2].data?.model, "chosen/model");
});