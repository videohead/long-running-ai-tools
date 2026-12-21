import { defineConfig, devices } from "@playwright/test";

// Standalone smoke config for driving the LIVE deployment over TLS. Bypasses the
// repo config's hardcoded localhost baseURL and its webServer launch (the live
// server is already running). Used only by tests/e2e/chat-smoke.test.ts.
export default defineConfig({
  testDir: "./tests",
  testMatch: /e2e\/chat-smoke\.test\.ts/,
  timeout: 180_000,
  retries: 0,
  workers: 1,
  reporter: "line",
  outputDir: "/tmp/pw-results",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.SMOKE_BASE_URL ?? "https://videohead.duckdns.org",
    ignoreHTTPSErrors: true,
    trace: "off",
    screenshot: "off",
    video: "off",
  },
  projects: [{ name: "smoke", use: {} }],
});
