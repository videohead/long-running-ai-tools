import assert from "node:assert/strict";
import test from "node:test";
import { presentAgentFrameworkOutput } from "../../lib/ai/agent-framework-presentation";

test("strips successful durable transport prose and keeps the report", () => {
  const result = presentAgentFrameworkOutput(
    "The durable task completed and MAF verified the evidence (verdict: PASS).\n## Plan\n1. Inspect\n\n## Results\nDone."
  );

  assert.equal(result.isFailure, false);
  assert.equal(result.kind, "markdown");
  assert.equal(result.content, "## Plan\n1. Inspect\n\n## Results\nDone.");
  assert.equal(result.verdict, "PASS");
});

test("marks non-passing durable output as failure and keeps report markdown", () => {
  const result = presentAgentFrameworkOutput(
    "The durable task completed without a passing verification (status: failed, verdict: FAIL).\n## Plan\n1. Build\n\n## Verification: FAIL\nBuild failed."
  );

  assert.equal(result.isFailure, true);
  assert.equal(result.kind, "markdown");
  assert.equal(
    result.content,
    "## Plan\n1. Build"
  );
  assert.equal(result.verdict, "FAIL");
  assert.equal(result.verification, "## Verification: FAIL\nBuild failed.");
});

test("verification remains separate from malformed report Markdown", () => {
  const result = presentAgentFrameworkOutput("The durable task completed without a passing verification (status: partial, verdict: PARTIAL).\n## Results\n[unfinished link](\n\n## Verification: PARTIAL\nTest evidence is missing.");
  assert.equal(result.verdict, "PARTIAL");
  assert.match(result.verification ?? "", /Test evidence is missing/);
  assert.doesNotMatch(result.content, /Test evidence is missing/);
});

test("extracts task reports from legacy task wrappers", () => {
  const result = presentAgentFrameworkOutput(
    "The Agent Framework task finished (verdict: PASS). Report only evidenced work.\nTask report:\n## Results\nValidated."
  );

  assert.equal(result.isFailure, false);
  assert.equal(result.content, "## Results\nValidated.");
});

test("turns legacy task platform tracebacks into wrapping operational prose", () => {
  const result = presentAgentFrameworkOutput(
    'Both attempts failed:\n```\nRuntimeError: Agent Framework task failed: task finished\ntask_platform_failure={"category":"unknown","code":"execution.unknown","retryable":false,"outcome_ambiguous":true,"summary":"Execution failed for an unclassified reason."}\n```'
  );

  assert.equal(result.kind, "failure");
  assert.equal(result.isFailure, true);
  assert.match(result.content, /planner model timeout/i);
  assert.doesNotMatch(result.content, /```|RuntimeError|\{"category"/);
});
