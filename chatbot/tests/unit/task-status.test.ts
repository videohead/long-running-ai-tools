import assert from "node:assert/strict";
import test from "node:test";
import { isTaskStatus, taskStatusFromReport, taskStatusPart } from "../../lib/task-status";

test("task indicators distinguish verified, partial, failed and cancelled reports", () => {
  assert.equal(taskStatusFromReport("The durable task completed and MAF verified the evidence (verdict: PASS)."), "verified");
  assert.equal(taskStatusFromReport("The durable task completed without a passing verification (status: partial)."), "partial");
  assert.equal(taskStatusFromReport("The durable task FAILED. Report this to the user"), "failed");
  assert.equal(taskStatusFromReport("The durable task was cancelled at the user's request"), "cancelled");
});

test("narration and transport failures never imply verified success", () => {
  for (const text of ["Success!", "HTTP 200", "Lost contact with the harness", "Task submitted", "VERDICT: PASS"]) {
    assert.equal(taskStatusFromReport(text), "unknown");
  }
  assert.equal(taskStatusPart("Success!").type, "data-task-status");
  assert.equal(isTaskStatus("toString"), false);
  assert.equal(isTaskStatus("partial"), true);
});