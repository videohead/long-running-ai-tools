import assert from "node:assert/strict";
import test from "node:test";
import { isTaskStatus, taskStatusFromParts, taskStatusFromReport, taskStatusPart } from "../../lib/task-status";
import { restoreMessageParts } from "../../lib/message-attribution";

test("task indicators distinguish verified, partial, failed and cancelled reports", () => {
  assert.equal(taskStatusFromReport("  The durable task completed and MAF verified the evidence (verdict: PASS)."), "verified");
  assert.equal(taskStatusFromReport("The durable task completed without a passing verification (status: partial)."), "partial");
  assert.equal(taskStatusFromReport("The durable task FAILED. Report this to the user"), "failed");
  assert.equal(taskStatusFromReport("The durable task was cancelled at the user's request"), "cancelled");
  assert.equal(taskStatusFromReport("The durable task needs user input before it can continue."), "attention");
  assert.equal(taskStatusFromReport("The durable task completed and MAF verified the evidence, but report delivery failed."), "delivery_failed");
});

test("narration and transport failures never imply verified success", () => {
  for (const text of ["Success!", "HTTP 200", "Lost contact with the harness", "Task submitted", "VERDICT: PASS", "The user needs input to finish"]) {
    assert.equal(taskStatusFromReport(text), "unknown");
  }
  assert.equal(taskStatusPart("Success!").type, "data-task-status");
  assert.equal(isTaskStatus("toString"), false);
  assert.equal(isTaskStatus("partial"), true);
});

test("history reads structured task state without interpreting ordinary prose", () => {
  assert.equal(taskStatusFromParts([{ type: "data-durable-reference", data: { runId: "saved-run" } }]), "unknown");
  assert.equal(taskStatusFromParts([{ type: "text", text: "The test failed yesterday but I fixed it" }]), null);
  assert.equal(taskStatusFromParts([{ type: "data-task-status", data: { status: "partial" } }]), "partial");
  assert.equal(taskStatusFromParts([{ type: "tool-delegateToAgentFramework", state: "output-available", output: "The Agent Framework task finished (verdict: PASS)." }]), "verified");
  assert.equal(taskStatusFromParts([{ type: "tool-delegateToAgentFramework", state: "output-error" }]), "unknown");
  assert.equal(taskStatusFromParts([{ type: "text", text: "The durable task completed without a passing verification (status: partial)." }]), "partial");
  assert.deepEqual(restoreMessageParts([{ type: "data-task-status", data: { status: "failed" } }, { type: "text", text: "Report" }]).parts, [{ type: "text", text: "Report" }]);
});