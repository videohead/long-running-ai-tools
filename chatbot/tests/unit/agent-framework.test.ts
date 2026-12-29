import assert from "node:assert/strict";
import { mock, test } from "node:test";
import {
  callAgentFramework,
  callAgentFrameworkPlatformTask,
  createAgentFrameworkTool,
  getDurableTaskSnapshot,
  registerDurableTask,
} from "../../lib/ai/tools/delegate-agent-framework";

test("forwards the model and session and reports only evidenced completion", async () => {
  const fetch = mock.method(
    globalThis,
    "fetch",
    (_url: string | URL | Request, init?: RequestInit) => {
      assert.deepEqual(JSON.parse(String(init?.body)), {
        message: "Implement the change",
        model: "test-model",
        session_id: "test-session",
      });
      return Promise.resolve(
        Response.json({
          finish_reason: "stop",
          pending_tasks: [],
          response: "Updated the component; typecheck passed.",
          status: "completed",
        })
      );
    }
  );
  try {
    const result = await callAgentFramework(
      "Implement the change",
      "test-session",
      "test-model"
    );
    assert.match(result, /run finished/);
    assert.match(result, /typecheck passed/);
    assert.doesNotMatch(result, /completed successfully|authoritative/);
  } finally {
    fetch.mock.restore();
  }
});

for (const [index, response] of [
  {
    finish_reason: "stop",
    pending_tasks: ["Wire the component", "Run the build"],
    response: "Let me continue.",
    status: "incomplete",
  },
  { response: "Let me start by exploring the project." },
  {
    finish_reason: "stop",
    pending_tasks: ["Run the build"],
    response: "Done",
    status: "completed",
  },
  {
    finish_reason: "length",
    pending_tasks: [],
    response: "Partial report",
    status: "completed",
  },
].entries()) {
  test(`does not present incomplete or legacy response ${index + 1} as completed work`, async () => {
    const fetch = mock.method(globalThis, "fetch", () =>
      Promise.resolve(Response.json(response))
    );
    try {
      const result = await callAgentFramework("Implement", "session");
      assert.match(result, /incomplete or its completion is unverified/);
      assert.match(result, /Host changes may already have been applied/);
      assert.doesNotMatch(result, /run finished|completed successfully/);
      if (response.pending_tasks?.length) {
        assert.match(result, new RegExp(response.pending_tasks[0]));
      }
    } finally {
      fetch.mock.restore();
    }
  });
}

test("surfaces HTTP failure details instead of claiming the harness is down", async () => {
  const fetch = mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      Response.json(
        { detail: "The selected model does not support tools" },
        { status: 502 }
      )
    )
  );
  try {
    const result = await callAgentFramework("Implement", "session");
    assert.match(result, /HTTP 502/);
    assert.match(result, /does not support tools/);
    assert.match(result, /host changes may already have been applied/);
  } finally {
    fetch.mock.restore();
  }
});

test("warns about partial changes on timeout", async () => {
  const fetch = mock.method(globalThis, "fetch", () => {
    throw new DOMException("Request timed out", "TimeoutError");
  });
  try {
    const result = await callAgentFramework("Implement", "session");
    assert.match(result, /timed out/);
    assert.match(result, /Host changes may already have been applied/);
  } finally {
    fetch.mock.restore();
  }
});

for (const [index, body] of [
  { response: "" },
  { status: "completed" },
].entries()) {
  test(`rejects empty or malformed success response ${index + 1}`, async () => {
    const fetch = mock.method(globalThis, "fetch", () =>
      Promise.resolve(Response.json(body))
    );
    try {
      const result = await callAgentFramework("Implement", "session");
      assert.match(result, /invalid response/);
      assert.doesNotMatch(result, /run finished|completed successfully/);
    } finally {
      fetch.mock.restore();
    }
  });
}

test("deduplicates identical requests but executes distinct requests serially", async () => {
  const submittedRunIds: string[] = [];
  const fetch = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request, init?: RequestInit) => {
      if (String(url).endsWith("/tasks")) {
        submittedRunIds.push(
          String(JSON.parse(String(init?.body ?? "{}")).run_id ?? "")
        );
        return Promise.resolve(
          Response.json({
            task_id: "task-one",
            session_id: "duplicate-test",
            status: "pending",
          })
        );
      }
      return Promise.resolve(
        Response.json({
          active: false,
          created_at: "2026-12-08T00:00:00Z",
          current_step: 1,
          error: null,
          finish_reason: "stop",
          history: [],
          last_event: "completed",
          progress_pct: 100,
          response: "Verified once",
          session_id: "duplicate-test",
          started_at: "2026-12-08T00:00:00Z",
          status: "completed",
          task_id: "task-one",
          total_steps: 1,
          updated_at: "2026-12-08T00:00:01Z",
          verdict: "PASS",
        })
      );
    }
  );
  try {
    const tool = createAgentFrameworkTool("duplicate-test");
    assert.ok(tool.execute);
    const first = tool.execute(
      { request: "Do the work" },
      { context: {}, messages: [], toolCallId: "one" }
    );
    const second = tool.execute(
      { request: "Do the work" },
      { context: {}, messages: [], toolCallId: "two" }
    );
    assert.deepEqual(await first, await second);
    const third = await tool.execute(
      { request: "Try a distinct follow-up" },
      { context: {}, messages: [], toolCallId: "three" }
    );
    assert.equal(third, await tool.execute(
      { request: "Try a distinct follow-up" },
      { context: {}, messages: [], toolCallId: "four" }
    ));
    assert.equal(fetch.mock.callCount(), 4);
    assert.equal(submittedRunIds.length, 2);
    assert.notEqual(submittedRunIds[0], submittedRunIds[1]);
  } finally {
    fetch.mock.restore();
  }
});

test("operator delegation uses platform submit and poll until verified", async () => {
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  let polls = 0;
  const progressMessages: string[] = [];
  const fetch = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request, init?: RequestInit) => {
      const target = String(url);
      if (target.endsWith("/platform/tasks")) {
        const body = JSON.parse(String(init?.body));
        assert.match(body.message, /Original user project references: @audiobrain/);
        assert.match(body.message, /under \/opt\/dev-projects/);
        assert.match(body.message, /precedence over guessed paths/);
        assert.ok(body.message.endsWith("Delegated request:\nNormalize this"));
        assert.deepEqual({ ...body, message: "Normalize this" }, {
          message: "Normalize this",
          model: "remote-test-model",
          run_id: "platform-run",
          session_id: "platform-session",
          subject_id: "user-a",
        });
        return Promise.resolve(
          Response.json({
            correlation_id: "platform-run",
            gateway_status: "queued",
            plan: [{ step: 1, title: "Normalize", detail: "Normalize", tools: [] }],
            platform_task_id: "platform-task",
            response: "",
            session_id: "platform-session",
            status: "admitted",
            verdict: null,
            verdict_summary: null,
          })
        );
      }
      assert.match(target, /\/platform\/tasks\/platform-session\?subject_id=user-a/);
      polls += 1;
      if (polls === 1) {
        return Promise.resolve(Response.json({
          correlation_id: "platform-run", gateway_status: "running", plan: [],
          platform_task_id: "platform-task", session_id: "platform-session", status: "paused",
          error: "Confirm /opt/dev-projects/play-platform",
          history: ["[1s] Intervention required: Confirm /opt/dev-projects/play-platform"],
        }));
      }
      return Promise.resolve(
        Response.json({
          correlation_id: "platform-run",
          gateway_status: "completed",
          plan: [{ step: 1, title: "Normalize", detail: "Normalize", tools: [] }],
          platform_task_id: "platform-task",
          response: "Evidence verified.",
          session_id: "platform-session",
          status: "verified",
          verdict: "PASS",
          verdict_summary: "Evidence verified.",
        })
      );
    }
  );
  try {
    const tool = createAgentFrameworkTool(
      "platform-session",
      "remote-test-model",
      { dataStream: { write(part: { data?: { message?: string } }) {
        if (part.data?.message) progressMessages.push(part.data.message);
      } } as never, modelName: "test", runId: "platform-run" },
      { subjectId: "user-a" },
      "Normalize @audiobrain for videohead@hotmail.com"
    );
    assert.ok(tool.execute);
    const result = await tool.execute(
      { request: "Normalize this" },
      { context: {}, messages: [], toolCallId: "platform" }
    );
    assert.match(String(result), /MAF verified the evidence/);
    assert.equal(fetch.mock.callCount(), 3);
    assert.ok(progressMessages.some((message) => message.startsWith("Paused for your input:")));
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("a cancelled durable task settles as cancelled, not failed", async () => {
  // The card's stop control cancels via the harness; the poll loop must
  // recognize the terminal "cancelled" status and report it as a deliberate
  // stop (host changes may already be applied), not as an execution failure.
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request) => {
      const target = String(url);
      if (target.endsWith("/platform/tasks")) {
        return Promise.resolve(
          Response.json({
            correlation_id: "platform-run",
            gateway_status: "queued",
            plan: [{ step: 1, title: "Normalize", detail: "Normalize", tools: [] }],
            platform_task_id: "platform-task",
            response: "",
            session_id: "platform-session",
            status: "admitted",
            verdict: null,
            verdict_summary: null,
          })
        );
      }
      return Promise.resolve(
        Response.json({
          correlation_id: "platform-run",
          gateway_status: "cancelled",
          plan: [{ step: 1, title: "Normalize", detail: "Normalize", tools: [] }],
          platform_task_id: "platform-task",
          response: "Partial work was applied.",
          session_id: "platform-session",
          status: "cancelled",
          verdict: null,
          verdict_summary: null,
        })
      );
    }
  );
  try {
    const tool = createAgentFrameworkTool(
      "platform-session",
      "remote-test-model",
      { dataStream: { write() {} } as never, modelName: "test", runId: "platform-run" },
      { subjectId: "user-a" }
    );
    assert.ok(tool.execute);
    const result = await tool.execute(
      { request: "Normalize this" },
      { context: {}, messages: [], toolCallId: "platform" }
    );
    assert.match(String(result), /cancelled at the user's request/);
    assert.doesNotMatch(String(result), /failed/i);
    assert.match(String(result), /Partial work was applied\./);
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

// Regression test: a fresh /platform/tasks submission (and some terminal
// polls) carry PlatformTaskState's literal dataclass default for
// step_status -- an EMPTY object `{}`, not an absent/undefined field.
// Zod's `.optional()` on the outer object does not help once the key is
// present; every inner field needs its own `.default()`. Without that,
// platformTaskSchema.parse() throws on literally every platform-task
// delegation, surfacing as a generic "harness is down" schema error.
test("parses an asynchronous routing response with an empty step_status", async () => {
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(
    globalThis,
    "fetch",
    (url: string | URL | Request) => {
      const target = String(url);
      if (target.endsWith("/platform/tasks")) {
        return Promise.resolve(
          Response.json({
            correlation_id: "platform-run",
            eta_seconds: null,
            gateway_status: "routing",
            history: [],
            plan: [],
            platform_task_id: "routing:platform-run",
            progress_pct: 0,
            response: "",
            session_id: "platform-session",
            status: "routing",
            step_status: {},
            verdict: null,
            verdict_summary: null,
          })
        );
      }
      return Promise.resolve(
        Response.json({
          correlation_id: "platform-run",
          gateway_status: "completed",
          plan: [{ step: 1, title: "Normalize", detail: "Normalize", tools: [] }],
          platform_task_id: "platform-task",
          response: "Evidence verified.",
          session_id: "platform-session",
          status: "verified",
          step_status: {},
          verdict: "PASS",
          verdict_summary: "Evidence verified.",
        })
      );
    }
  );
  try {
    const result = await callAgentFrameworkPlatformTask(
      "Normalize this",
      "platform-session",
      "user-a",
      "platform-run"
    );
    assert.match(result, /MAF verified the evidence/);
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("platform submission errors retain the upstream detail", async () => {
  const fetch = mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      Response.json(
        {
          detail: {
            error: "task_gateway_unavailable",
            message: "Task gateway returned HTTP 422: message too long",
          },
        },
        { status: 503 }
      )
    )
  );
  try {
    await assert.rejects(
      callAgentFrameworkPlatformTask(
        "Implement",
        "platform-session",
        "user-a",
        "platform-run"
      ),
      /HTTP 503.*HTTP 422.*message too long/
    );
  } finally {
    fetch.mock.restore();
  }
});

// Regression test for the "sleepy UI" work: every data-waiting-status emitted
// for a delegation must (a) carry the delegation's tool-call id so concurrent
// agents render as separate cards instead of overwriting one shared slot, and
// (b) carry a numeric silentSinceS so the UI can label a quiet-but-alive run
// instead of leaving it identical to a hang.
test("delegation progress is keyed by tool-call id and carries a silence timer", async () => {
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      Response.json({
        correlation_id: "corr",
        gateway_status: "completed",
        platform_task_id: "platform-task",
        response: "Evidence verified.",
        session_id: "platform-session",
        status: "verified",
        verdict: "PASS",
        verdict_summary: "Evidence verified.",
      })
    )
  );
  const writes: Array<{ data?: Record<string, unknown>; type?: string }> = [];
  try {
    const tool = createAgentFrameworkTool(
      "platform-session",
      "remote-test-model",
      {
        dataStream: {
          write(part: { data?: Record<string, unknown>; type?: string }) {
            writes.push(part);
          },
        } as never,
        modelName: "test",
        runId: "platform-run",
      },
      { subjectId: "user-a" }
    );
    assert.ok(tool.execute);
    await tool.execute(
      { request: "Normalize this" },
      { context: {}, messages: [], toolCallId: "call-42" }
    );
    const statuses = writes.filter(
      (w) => w.type === "data-waiting-status" && w.data
    );
    assert.ok(statuses.length > 0, "expected at least one waiting-status");
    for (const status of statuses) {
      assert.equal(
        status.data?.delegationId,
        "call-42",
        "progress must carry the delegation's tool-call id"
      );
      assert.equal(
        typeof status.data?.silentSinceS,
        "number",
        "progress must carry a numeric silence timer"
      );
      assert.ok(
        Number.isFinite(status.data?.silentSinceS as number),
        "silence timer must be finite"
      );
    }
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("a step timeout is surfaced to the user live and not retried", async () => {
  // Keep the human in the loop: when the harness reports a step failure/
  // timeout in its event history, the delegation card must show it while the
  // run is still settling, and the terminal result must instruct the model to
  // report it verbatim instead of silently retrying the same scope.
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(globalThis, "fetch", (url: string | URL | Request) => {
    const target = String(url);
    if (target.endsWith("/platform/tasks")) {
      return Promise.resolve(
        Response.json({
          correlation_id: "corr",
          gateway_status: "queued",
          plan: [{ step: 1, title: "Review docs", detail: "Review", tools: [] }],
          platform_task_id: "platform-task",
          response: "",
          session_id: "timeout-session",
          status: "admitted",
          verdict: null,
          verdict_summary: null,
        })
      );
    }
    return Promise.resolve(
      Response.json({
        correlation_id: "corr",
        error:
          "TIMEOUT: step 1 exceeded the 600s wall-time budget and was stopped. " +
          "This is a timeout, NOT a service outage.",
        gateway_status: "failed",
        history: [
          "[12s] executing step 1: Review docs",
          "[612s] step 1 failed: TIMEOUT: step 1 exceeded the 600s wall-time budget",
        ],
        plan: [{ step: 1, title: "Review docs", detail: "Review", tools: [] }],
        platform_task_id: "platform-task",
        response: "",
        session_id: "timeout-session",
        status: "failed",
        verdict: null,
        verdict_summary: null,
      })
    );
  });
  const writes: Array<{ data?: Record<string, unknown>; type?: string }> = [];
  try {
    const tool = createAgentFrameworkTool(
      "timeout-session",
      "remote-test-model",
      {
        dataStream: {
          write(part: { data?: Record<string, unknown>; type?: string }) {
            writes.push(part);
          },
        } as never,
        modelName: "test",
        runId: "timeout-run",
      },
      { subjectId: "user-a" }
    );
    assert.ok(tool.execute);
    const result = await tool.execute(
      { request: "Review the docs" },
      { context: {}, messages: [], toolCallId: "call-timeout" }
    );
    // The card must have shown the failure event live.
    const statuses = writes.filter(
      (w) => w.type === "data-waiting-status" && w.data
    );
    const sawFailureOnCard = statuses.some((status) =>
      String(status.data?.message ?? "").includes("TIMEOUT")
    );
    assert.ok(
      sawFailureOnCard,
      "the delegation card must surface the step timeout live"
    );
    // The terminal result must tell the model to report it, not retry.
    assert.match(String(result), /FAILED/);
    assert.match(String(result), /do NOT retry the same request unchanged/);
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("delegation progress carries the model's live tok/s", async () => {
  // A long step can look silent while the model is actually decoding. The
  // harness mirrors LiteLLM throughput into runner_status; the
  // waiting-status writes must carry a numeric runnerTokensPerS while a
  // positive rate is reported, and stay absent when it is null/unreachable.
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(globalThis, "fetch", (url: string | URL | Request) => {
    const target = String(url);
    if (target.endsWith("/platform/tasks")) {
      return Promise.resolve(
        Response.json({
          correlation_id: "corr",
          gateway_status: "queued",
          plan: [{ step: 1, title: "Long job", detail: "Work", tools: [] }],
          platform_task_id: "platform-task",
          response: "",
          runner_status: {
            tokens_per_s: 51.2,
            model: "openai/qwen4-35b-a3b",
            source: "recent",
          },
          session_id: "rate-session",
          status: "admitted",
          verdict: null,
          verdict_summary: null,
        })
      );
    }
    return Promise.resolve(
      Response.json({
        correlation_id: "corr",
        gateway_status: "completed",
        plan: [{ step: 1, title: "Long job", detail: "Work", tools: [] }],
        platform_task_id: "platform-task",
        response: "Done.",
        runner_status: null,
        session_id: "rate-session",
        status: "verified",
        verdict: "PASS",
        verdict_summary: "Done.",
      })
    );
  });
  const writes: Array<{ data?: Record<string, unknown>; type?: string }> = [];
  try {
    const tool = createAgentFrameworkTool(
      "rate-session",
      "local-test-model",
      {
        dataStream: {
          write(part: { data?: Record<string, unknown>; type?: string }) {
            writes.push(part);
          },
        } as never,
        modelName: "test",
        runId: "rate-run",
      },
      { subjectId: "user-a" }
    );
    assert.ok(tool.execute);
    await tool.execute(
      { request: "Do the long job" },
      { context: {}, messages: [], toolCallId: "call-rate" }
    );
    const statuses = writes.filter(
      (w) => w.type === "data-waiting-status" && w.data
    );
    assert.ok(statuses.length > 0, "expected at least one waiting-status");
    const withRate = statuses.filter(
      (status) => typeof status.data?.runnerTokensPerS === "number"
    );
    assert.ok(
      withRate.length > 0,
      "progress must carry the runner's live tok/s while it is generating"
    );
    for (const status of withRate) {
      assert.equal(
        status.data?.runnerTokensPerS,
        51.2,
        "runner rate must be the harness-reported value"
      );
      assert.equal(status.data?.runnerBusy, true);
    }
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("durable-task registry backs the browser re-attach channel", async () => {
  // D1/D3: while a delegation runs, GET /api/tasks/progress reads the
  // process-level registry so a refreshed page can re-attach. The entry
  // must exist synchronously after registration (the route emits the first
  // card status from it) and disappear once the task settles.
  process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS = "0";
  const fetch = mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      Response.json({
        correlation_id: "corr",
        gateway_status: "completed",
        platform_task_id: "platform-task",
        response: "Evidence verified.",
        session_id: "registry-session",
        status: "verified",
        verdict: "PASS",
        verdict_summary: "Evidence verified.",
      })
    )
  );
  const snapshots: Array<Record<string, unknown>> = [];
  try {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const registered = registerDurableTask(
      "registry-session",
      "call-registry",
      gate.then(() => "done"),
      (snapshot) => snapshots.push(snapshot)
    );
    assert.equal(registered, true, "first registration for a chat wins");
    // A second concurrent registration for the same chat must be refused
    // so the caller can fall back to blocking in-stream progress.
    const duplicate = registerDurableTask(
      "registry-session",
      "call-duplicate",
      Promise.resolve("other"),
      () => {}
    );
    assert.equal(duplicate, false, "registry holds one task per chat");
    assert.equal(getDurableTaskSnapshot("registry-session")?.delegationId, "call-registry");
    assert.ok(
      snapshots.length > 0 && snapshots[0].message,
      "registration emits the initial snapshot synchronously"
    );
    release();
    await gate;
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(
      getDurableTaskSnapshot("registry-session")?.terminal,
      true,
      "settled tasks must remain observable"
    );
  } finally {
    delete process.env.CHATBOT_PLATFORM_POLL_INTERVAL_MS;
    fetch.mock.restore();
  }
});

test("durable completion waits for persistence before becoming terminal", async () => {
  let releaseSave: () => void = () => {};
  const saved = new Promise<void>((resolve) => { releaseSave = resolve; });
  const persisted: string[] = [];
  registerDurableTask("save-order", "save-order-call", Promise.resolve("final evidence"), () => {}, async (text) => {
    persisted.push(text);
    await saved;
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(persisted, ["final evidence"]);
  assert.notEqual(getDurableTaskSnapshot("save-order")?.terminal, true);
  releaseSave();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(getDurableTaskSnapshot("save-order")?.status, "completed");
  assert.equal(getDurableTaskSnapshot("save-order")?.terminal, true);
  assert.equal(getDurableTaskSnapshot("save-order")?.taskStatus, "unknown");
  assert.equal(registerDurableTask("save-order", "next-call", Promise.resolve("next"), () => {}), true);
});

test("durable persistence failure remains visible without claiming delivery", async () => {
  registerDurableTask("save-failure", "save-failure-call", Promise.resolve("evidence"), () => {}, async () => {
    throw new Error("Database unavailable");
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(getDurableTaskSnapshot("save-failure")?.status, "failed");
  assert.equal(getDurableTaskSnapshot("save-failure")?.taskStatus, "delivery_failed");
  assert.match(getDurableTaskSnapshot("save-failure")?.message ?? "", /delivery failed/);
});

test("platform clarification is returned without repeated polling", async () => {
  const fetch = mock.method(globalThis, "fetch", () => Promise.resolve(Response.json({
    session_id: "clarify", platform_task_id: "confirm:clarify", correlation_id: "clarify",
    status: "awaiting_confirmation", gateway_status: "awaiting_confirmation",
    response: "Which project should I read?",
  })));
  try {
    const result = await callAgentFrameworkPlatformTask("Read the project", "clarify", "user", "run");
    assert.equal(result, "Which project should I read?");
    assert.equal(fetch.mock.callCount(), 1);
  } finally {
    fetch.mock.restore();
  }
});

test("reports an active conversation as busy, not an outage", async () => {
  process.env.CHATBOT_BUSY_SESSION_WATCH_TIMEOUT_MS = "0";
  const fetch = mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      Response.json({ detail: "Already active" }, { status: 409 })
    )
  );
  try {
    const result = await callAgentFramework("Implement", "busy-test");
    assert.match(result, /previously active/);
    assert.match(result, /No new work was started/);
    assert.match(result, /not finished within the wait window/);
    assert.doesNotMatch(result, /request failed|run finished/);
  } finally {
    delete process.env.CHATBOT_BUSY_SESSION_WATCH_TIMEOUT_MS;
    fetch.mock.restore();
  }
});
