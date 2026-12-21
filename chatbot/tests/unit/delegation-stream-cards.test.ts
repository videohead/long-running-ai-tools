import assert from "node:assert/strict";
import { test } from "node:test";
import { buildStreamCards } from "../../components/chat/delegation-stream-cards";
import type { WaitingStatusData } from "../../lib/types";

// Unit coverage for the delegation stream-card carousel's card builder:
// precedence ordering (failures first, then narration, tools, plan),
// failure-line extraction, and empty-status handling. The DOM interactions
// (hide/show, scrolling) are e2e territory; this covers the data shaping.

function status(overrides: Partial<WaitingStatusData>): WaitingStatusData {
  return {
    message: "test",
    modelId: "",
    modelName: "",
    phase: "thinking",
    ...overrides,
  };
}

test("buildStreamCards returns nothing without a status", () => {
  assert.deepEqual(buildStreamCards(undefined), []);
});

test("buildStreamCards orders failure cards first", () => {
  const cards = buildStreamCards(
    status({
      history: [
        "[10s] executing step 1",
        "[612s] step 1 failed: TIMEOUT: exceeded the 600s budget",
      ],
      narration: ["Reading the docs..."],
      toolActivity: [{ error: false, step: 1, tool: "read_file" }],
    })
  );

  assert.ok(cards.length >= 3);
  assert.equal(cards[0]?.kind, "failure");
  assert.equal(cards[0]?.precedence, 0);
  // The failure card carries only the failure lines, stripped of timestamps.
  assert.ok(
    cards[0]?.lines.every((line) => !line.startsWith("[")),
    JSON.stringify(cards[0]?.lines)
  );
  // Precedence is non-decreasing across the carousel.
  for (let i = 1; i < cards.length; i++) {
    assert.ok((cards[i]?.precedence ?? 0) >= (cards[i - 1]?.precedence ?? 0));
  }
});

test("buildStreamCards surfaces narration and tool activity", () => {
  const cards = buildStreamCards(
    status({
      narration: ["First thought. ", "Second thought. ", "Third."],
      toolActivity: [
        { error: false, step: 1, tool: "read_file" },
        { error: false, step: 1, tool: "read_file" },
        { error: true, step: 1, tool: "execute_command" },
      ],
    })
  );

  const narration = cards.find((card) => card.kind === "narration");
  const tools = cards.find((card) => card.kind === "tools");
  assert.ok(narration, "narration card missing");
  assert.ok(tools, "tools card missing");
  assert.equal(narration?.lines.length, 3);
  // Tool counts aggregate per tool name.
  assert.ok(
    tools?.lines.some((line) => line.includes("read_file ×2")),
    JSON.stringify(tools?.lines)
  );
  // The failed call is marked in the recent-activity lines.
  assert.ok(
    tools?.lines.some((line) => line.includes("execute_command (failed)")),
    JSON.stringify(tools?.lines)
  );
});

test("buildStreamCards shows a tool error while its step is still running", () => {
  const cards = buildStreamCards(
    status({
      history: [
        "[5s] executing step 1: Read instructions",
        "[8s] step 1 tool execute_command failed: No such directory",
      ],
      narration: ["Trying the corrected working directory."],
    })
  );

  assert.equal(cards[0]?.kind, "failure");
  assert.ok(
    cards[0]?.lines.some((line) => line.includes("execute_command failed: No such directory"))
  );
});

test("buildStreamCards keeps the plan timeline last", () => {
  const cards = buildStreamCards(
    status({
      history: ["[0s] task started", "[5s] executing step 1: Map docs"],
      narration: ["Thinking..."],
    })
  );

  const steps = cards.find((card) => card.kind === "steps");
  assert.ok(steps, "steps card missing");
  assert.equal(steps?.precedence, 3);
  // Timestamp prefixes are stripped for display.
  assert.ok(
    steps?.lines.every((line) => !line.startsWith("[")),
    JSON.stringify(steps?.lines)
  );
});