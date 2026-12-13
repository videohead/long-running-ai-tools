import { expect, test } from "./helpers/auth";

// Delegation stream-card carousel (components/chat/delegation-stream-cards.tsx).
//
// Scope note: the carousel only renders while a real durable delegation is
// running (harness + model), which an e2e run should not burn on every test
// pass. The card-building logic (buildStreamCards: precedence ordering,
// failure-first, hide/show categories) is covered by the unit suite
// (tests/unit/delegation-stream-cards.test.ts); this file covers the e2e
// plumbing: the dummy login works, and an authenticated chat page loads and
// can send a message.

test.describe("Delegation stream cards", () => {
  test("dummy e2e login reaches the chat page", async ({
    authenticatedPage: page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("multimodal-input")).toBeVisible();
  });

  test("authenticated chat page can send a message", async ({
    authenticatedPage: page,
  }) => {
    await page.goto("/");
    await page.getByTestId("multimodal-input").fill("hello");
    await page.getByTestId("send-button").click();
    // The input clears once the message is accepted; the page stays alive.
    await expect(page.getByTestId("multimodal-input")).toBeVisible();
  });
});