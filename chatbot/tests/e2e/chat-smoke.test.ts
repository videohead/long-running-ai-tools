import { expect, test } from "@playwright/test";

// Focused smoke test for the "chat did nothing" regression: log in with the
// real auth service, send an @play-platform message, and assert the assistant
// actually streams a response (not a silent multi-minute stall). Uses the real
// test account because the dummy login is disabled in production builds.
//
// Run against the live deployment:
//   PLAYWRIGHT_BASE_URL=https://videohead.duckdns.org \
//   SMOKE_EMAIL=ui-layout-test@playwright.com SMOKE_PASSWORD='UiLayout123!' \
//   pnpm exec playwright test tests/e2e/chat-smoke.test.ts

const EMAIL = process.env.SMOKE_EMAIL ?? "ui-layout-test@playwright.com";
const PASSWORD = process.env.SMOKE_PASSWORD ?? "UiLayout123!";

test.setTimeout(300_000);

test("chat responds to an @play-platform message", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/login"), {
    timeout: 20_000,
  });

  const input = page.getByTestId("multimodal-input");
  await input.waitFor({ state: "visible", timeout: 15_000 });
  await input.fill(
    "@play-platform In one short sentence, what is this project for?"
  );
  await page.getByTestId("send-button").click();

  // The assistant message should appear and acquire real text content. This is
  // the assertion that failed before: previously nothing ever rendered. Allow a
  // generous window: the local reasoning-first model can spend a while in
  // reasoning_content before the first visible content token.
  const assistant = page.getByTestId("message-assistant").last();
  await assistant.waitFor({ state: "attached", timeout: 90_000 });

  // Wait for non-empty streamed content (allows for a reasoning-first model).
  const content = assistant.getByTestId("message-content");
  // The local reasoning-first model spends a long time in reasoning_content
  // before the first visible token (observed ~3 min). Allow for that.
  await expect(content).not.toBeEmpty({ timeout: 240_000 });

  const text = (await content.innerText()).trim();
  expect(text.length).toBeGreaterThan(0);
  // Sanity: it should be an actual answer, not an empty shell.
  expect(text.length).toBeGreaterThan(10);
});
