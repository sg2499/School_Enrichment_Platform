import { defineConfig, devices } from "@playwright/test";

/**
 * The browser smoke tests (Phase 6 Batch 2E, P6-D4): the four sign-ins, a
 * child's practice from start to submit, a teacher's marking page, and two
 * teachers sharing one browser, in Chromium, Firefox and WebKit (Safari's
 * engine).
 *
 * They run against a LOCAL copy only: the API and the built frontend started
 * by CI's `frontend-e2e-tests` job (or by hand), over a database seeded by
 * backend/scripts/seed_e2e.py, which writes the throw-away accounts to
 * E2E_ACCOUNTS_FILE. No production address appears here, and a base address
 * that is not this machine is refused.
 *
 * Only tests/e2e/*.spec.ts: the unit tests (tests/unit/*.test.mjs) belong to
 * scripts/run-unit-tests.mjs and must never be picked up here.
 */
const baseURL = process.env.E2E_BASE_URL ?? "http://localhost:3000";
const host = new URL(baseURL).hostname;
if (host !== "localhost" && host !== "127.0.0.1") {
  throw new Error(`E2E_BASE_URL must be this machine (localhost), not ${host}. The smoke tests never run against a real site.`);
}

export default defineConfig({
  testDir: "tests/e2e",
  testMatch: "**/*.spec.ts",
  // One test at a time: each browser has its own people (the seed makes
  // them per project), and sign-ins queue at the server's password check
  // anyway, so running side by side would only add waiting.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  // No retries while the job is on trial: green has to mean it passed the
  // first time, so a flaky test shows up before the job becomes required.
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
    locale: "en-IN",
    timezoneId: "Asia/Kolkata",
  },
  // Each browser keeps its own results folder: CI runs one browser per step,
  // and a run empties its folder first, so a shared one would lose the
  // traces of the browser before it.
  projects: [
    {
      name: "chromium",
      outputDir: "test-results/chromium",
      // E2E_CHROME_CHANNEL=chrome runs it in an installed Google Chrome
      // instead of Playwright's own Chromium (only for a machine that cannot
      // download browsers). CI leaves it unset.
      use: { ...devices["Desktop Chrome"], channel: process.env.E2E_CHROME_CHANNEL || undefined },
    },
    { name: "firefox", outputDir: "test-results/firefox", use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", outputDir: "test-results/webkit", use: { ...devices["Desktop Safari"] } },
  ],
});
