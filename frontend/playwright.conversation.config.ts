// Session 141 lane E2E — the conversational-Ask LIVE e2e (e2e/conversation.spec.ts).
//
// No globalSetup / webServer: the spec drives an ALREADY-RUNNING dev stack (the
// eval/reports/session-138/ui/devstack/devapi.sh pattern: this checkout's code + a fresh `npm run build` dist,
// served by uvicorn against a throwaway clone of `km` with a run-local km.toml whose [conversation].enabled = true).
// Every model call goes through that stack's LiteLLM gateway; the browser itself only talks to 127.0.0.1.
//
// The spec is skipped unless KM_E2E_LIVE=1 AND this config set KM_E2E_CONV_HARNESS=1 (below), so `npx playwright
// test` (the offline harness, playwright.config.ts, which also collects the file) never runs it, even with
// KM_E2E_LIVE=1 in the environment. Run it with:
//   KM_E2E_LIVE=1 KM_E2E_CONV_ORIGIN=http://127.0.0.1:<port> KM_E2E_CONV_USER=<throwaway user> \
//   KM_E2E_CONV_PASSWORD=<its password> KM_E2E_CONV_QUESTION="<a first question>" \
//   [KM_E2E_CONV_RECORD=<run record .json>] [KM_E2E_CONV_SHOTS=<local-only dir>] \
//   npx playwright test --config playwright.conversation.config.ts
import { defineConfig, devices } from "@playwright/test";

// The spec runs only under THIS config (plus KM_E2E_LIVE=1): the offline harness never sets this marker.
process.env.KM_E2E_CONV_HARNESS = "1";

export default defineConfig({
  testDir: "./e2e",
  testMatch: /conversation\.spec\.ts$/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  // Four live turns (each up to a few minutes on a shared engine) plus resume, rename, star and export.
  timeout: 20 * 60_000,
  outputDir: process.env.KM_E2E_CONV_OUTPUT ?? "test-results/conversation",
  use: {
    baseURL: process.env.KM_E2E_CONV_ORIGIN ?? "http://127.0.0.1:8751",
    ...devices["Desktop Chrome"],
    viewport: { width: 1440, height: 1000 },
    acceptDownloads: true,
    // An action never waits out the 20-minute test budget (a missing element fails in 30 s).
    actionTimeout: 30_000,
    // A failure trace would carry corpus text: none is kept (screenshots go to KM_E2E_CONV_SHOTS only).
    trace: "off",
    screenshot: "off",
    video: "off",
  },
});
