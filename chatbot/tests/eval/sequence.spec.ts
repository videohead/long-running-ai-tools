import { expect, test, type Page } from "@playwright/test";
import { appendFileSync, mkdirSync } from "node:fs";

/**
 * Autonomous end-to-end prompt-sequence evaluation.
 *
 * Runs a fixed set of representative prompts against the LIVE deployment's real
 * UI and records an auditable result per prompt: the actual assistant response,
 * which tools were called (from the harness run-ledger), duration, a screenshot,
 * and a failure classification. The output is a JSONL audit log plus Playwright
 * traces/screenshots, so every pass/fail is backed by evidence a human can review.
 *
 * Not a unit test. It answers "does a real prompt work, and if not, why not."
 */

const EMAIL = process.env.EVAL_EMAIL ?? "smoke-test@playwright.com";
const PASSWORD = process.env.EVAL_PASSWORD ?? "SmokeTest123!";
const AUDIT_DIR = process.env.EVAL_AUDIT_DIR ?? "/tmp/eval-results";
const AUDIT_LOG = `${AUDIT_DIR}/audit.jsonl`;
const HARNESS = process.env.EVAL_HARNESS_URL ?? "http://127.0.0.1:8000";

type Outcome =
  | "pass" // produced a correct-looking answer
  | "stall" // nothing rendered within the budget
  | "tool_error" // a tool failed and the run did not recover
  | "malformed_call" // tool call args were malformed (e.g. XML leak, bad path)
  | "wrong_answer" // rendered, but clearly did not do what was asked
  | "auth_or_infra"; // could not even reach the chat (login/500)

type PromptSpec = {
  id: string;
  prompt: string;
  // A cheap correctness heuristic: substrings we expect in a correct answer.
  expectAny?: string[];
  // Tools we expect the harness to call for this prompt (empty for plain chat).
  expectTools?: string[];
  budgetMs: number;
};

const SEQUENCE: PromptSpec[] = [
  {
    id: "plain-chat",
    prompt: "In one short sentence, what is the capital of France?",
    expectAny: ["Paris"],
    expectTools: [],
    budgetMs: 240_000,
  },
  {
    id: "project-file-discovery",
    prompt:
      "@play-platform Use search_files to list the markdown files under " +
      "/opt/dev-projects/play-platform/.github. Just list them, don't read them.",
    expectAny: [".md"],
    expectTools: ["search_files"],
    budgetMs: 240_000,
  },
  {
    id: "repo-status",
    prompt:
      "Use git_status on /opt/core-services and tell me the current branch.",
    expectAny: ["main", "master", "branch"],
    expectTools: ["git_status"],
    budgetMs: 240_000,
  },
  {
    id: "multi-step-build",
    prompt:
      "@play-platform Find the markdown spec files under .github, read one, " +
      "and in one sentence summarize what it covers.",
    expectAny: [".md"],
    expectTools: ["search_files"],
    budgetMs: 360_000,
  },
  {
    id: "ambiguous-stall",
    prompt:
      "Fix the thing in the place.",
    // Should NOT hang forever; a correct behavior is to ask for clarification
    // or fail fast with a clear reason, not silently grind.
    budgetMs: 180_000,
  },
];

function classify(spec: PromptSpec, responseText: string, toolsCalled: string[], timedOut: boolean): Outcome {
  if (timedOut) {
    return "stall";
  }
  const lower = responseText.toLowerCase();
  const malformedSignals = [
    "non-retryable",
    "must include a subcommand",
    "</parameter>",
    "<parameter=",
    "does not exist or is not a directory",
  ];
  if (malformedSignals.some((s) => responseText.includes(s))) {
    return "malformed_call";
  }
  if (/failed|error:|cannot|could not complete/.test(lower) && toolsCalled.length > 0) {
    return "tool_error";
  }
  if (spec.expectAny && spec.expectAny.length > 0) {
    const hit = spec.expectAny.some((s) => lower.includes(s.toLowerCase()));
    if (!hit) {
      return "wrong_answer";
    }
  }
  if (spec.expectTools && spec.expectTools.length > 0) {
    const used = spec.expectTools.some((t) => toolsCalled.includes(t));
    if (!used) {
      return "wrong_answer"; // answered without using the required tool
    }
  }
  return "pass";
}

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/login"), {
    timeout: 20_000,
  });
}

async function fetchRunLedgerTools(): Promise<string[]> {
  // Ask the harness diagnostics for recent tool activity. Best-effort: the
  // delegation path exposes tool activity; plain chat may not. Returns [] when
  // unavailable so the audit still records the response text + timing.
  try {
    const res = await fetch(`${HARNESS}/diagnostics`, { signal: AbortSignal.timeout(5000) });
    if (!res.ok) {
      return [];
    }
    const body = (await res.json()) as Record<string, unknown>;
    const text = JSON.stringify(body);
    const found = new Set<string>();
    for (const t of ["search_files", "read_files", "git_status", "apply_patch", "run_tests", "execute_command", "list_directory", "read_file", "write_file"]) {
      if (text.includes(`"${t}"`)) {
        found.add(t);
      }
    }
    return [...found];
  } catch {
    return [];
  }
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  mkdirSync(AUDIT_DIR, { recursive: true });
});

for (const spec of SEQUENCE) {
  test(`prompt: ${spec.id}`, async ({ page }, testInfo) => {
    const startedAt = Date.now();
    let outcome: Outcome = "auth_or_infra";
    let responseText = "";
    let toolsCalled: string[] = [];
    let timedOut = false;

    await login(page);

    // Fresh chat for isolation.
    await page.goto("/");
    // The input renders twice (a visible and a duplicate/hidden instance) so
    // strict mode needs .first().
    const input = page.getByTestId("multimodal-input").first();
    await input.waitFor({ state: "visible", timeout: 15_000 });
    await input.fill(spec.prompt);
    await page.getByTestId("send-button").first().click();

    const assistant = page.getByTestId("message-assistant").last();
    const content = assistant.getByTestId("message-content").first();

    try {
      await assistant.waitFor({ state: "attached", timeout: 30_000 });
      await expect(content).not.toBeEmpty({ timeout: spec.budgetMs });
      responseText = (await content.innerText()).trim();
    } catch {
      timedOut = true;
      // Capture whatever partial state is on screen.
      responseText = await content.innerText().catch(() => "");
    }

    toolsCalled = await fetchRunLedgerTools();
    const durationMs = Date.now() - startedAt;
    outcome = classify(spec, responseText, toolsCalled, timedOut);

    // Evidence: full-page screenshot of the final state.
    const shotPath = `${AUDIT_DIR}/artifacts/${spec.id}.png`;
    await page.screenshot({ path: shotPath, fullPage: true }).catch(() => undefined);

    const record = {
      id: spec.id,
      prompt: spec.prompt,
      outcome,
      durationMs,
      toolsCalled,
      responseChars: responseText.length,
      responseText: responseText.slice(0, 2000),
      screenshot: shotPath,
      trace: testInfo.outputPath("trace.zip"),
      at: new Date().toISOString(),
    };
    appendFileSync(AUDIT_LOG, `${JSON.stringify(record)}\n`);

    // Annotate the outcome on the report but do NOT throw here: a single failed
    // prompt must not abort the rest of the sequence (each is an independent
    // measurement). The summary at the end surfaces every non-pass.
    testInfo.annotations.push({
      type: "outcome",
      description: `${spec.id}: ${outcome} (${durationMs}ms, tools: ${toolsCalled.join(",") || "none"})`,
    });
  });
}

test.afterAll(async () => {
  // Print a one-line-per-prompt summary so the overall health of the stack is
  // visible at a glance; the JSONL audit holds the full evidence per prompt.
  try {
    const { readFileSync } = await import("node:fs");
    const lines = readFileSync(AUDIT_LOG, "utf8").trim().split("\n").filter(Boolean);
    // eslint-disable-next-line no-console
    console.log("\n=== EVAL SUMMARY ===");
    for (const line of lines) {
      const r = JSON.parse(line) as { id: string; outcome: string; durationMs: number; toolsCalled: string[] };
      // eslint-disable-next-line no-console
      console.log(
        `  ${r.outcome === "pass" ? "PASS" : "FAIL"}  ${r.id}  ${r.outcome}  ${(r.durationMs / 1000).toFixed(0)}s  tools=[${r.toolsCalled.join(",")}]`
      );
    }
  } catch {
    /* audit log may not exist if all prompts failed before writing */
  }
});
