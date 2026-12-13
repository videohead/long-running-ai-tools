import { test as base, expect, type Page } from "@playwright/test";

// Shared login helper for e2e tests that need an authenticated session.
//
// Uses the test-only dummy login (E2E_AUTH_EMAIL / E2E_AUTH_PASSWORD in
// .env.local; see app/(auth)/auth.ts). Those vars are ignored in production
// builds, so this helper is a no-op risk only in non-production environments
// where the real auth service is expected to reject these credentials
// anyway. Tests that do not need auth should use the plain @playwright/test
// import instead.

export const E2E_EMAIL =
  process.env.E2E_AUTH_EMAIL ?? "e2e-ui-test@playwright.com";
export const E2E_PASSWORD =
  process.env.E2E_AUTH_PASSWORD ?? "e2e-ui-test-password";

export async function loginAsDummyUser(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(E2E_EMAIL);
  await page.getByLabel("Password").fill(E2E_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  // The login page redirects to "/" on success.
  await page.waitForURL((url) => !url.pathname.startsWith("/login"), {
    timeout: 15_000,
  });
}

// A test fixture that provides an already-authenticated page.
export const test = base.extend<{ authenticatedPage: Page }>({
  authenticatedPage: async ({ page }, use) => {
    await loginAsDummyUser(page);
    await use(page);
  },
});

export { expect };