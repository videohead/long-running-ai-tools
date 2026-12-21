import { defineConfig, devices } from "@playwright/test";

// Autonomous end-to-end evaluation config: drives the LIVE deployment's real UI
// with a sequence of representative prompts and captures auditable evidence
// (screenshots, traces, response text, tool activity) per prompt. The point is
// not unit coverage -- it is "does a real prompt produce a correct result, and
// if not, why not," recorded so problems can be reviewed and fixed.
const AUDIT_DIR = process.env.EVAL_AUDIT_DIR ?? "/tmp/eval-results";

export default defineConfig({
  testDir: "./tests",
  testMatch: /eval\/sequence\.spec\.ts/,
  timeout: 600_000, // a slow local model + multi-step tasks need headroom
  retries: 0,
  workers: 1, // sequential: prompts must not interleave on the live stack
  reporter: [["line"], ["json", { outputFile: `${AUDIT_DIR}/results.json` }]],
  outputDir: `${AUDIT_DIR}/artifacts`,
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.EVAL_BASE_URL ?? "https://videohead.duckdns.org",
    ignoreHTTPSErrors: true,
    trace: "on",
    screenshot: "on",
    video: "off",
  },
  projects: [{ name: "eval", use: {} }],
});
