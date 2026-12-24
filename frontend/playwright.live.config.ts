// OI-221 live-mode Playwright config: drives the DEPLOYED km-api (127.0.0.1:8080)
// with no globalSetup/webServer — for specs tagged @live that only touch the
// UNAUTHENTICATED production surface (SPA shell, assets, disabled docs).
//
// Exists because the full harness (playwright.config.ts) clones the km_e2e
// template, which is the known-empty fixture (CLAUDE.md: "pinned drained
// 15-page synthesis fixture ... does not exist. Rebuilding it is an open
// item") — until that rebuild, fixture-dependent specs cannot run at all.
// This config is the honest subset that can: real browser, real server,
// zero DB writes, zero credentials.
//
//   cd frontend && npx playwright test --config playwright.live.config.ts
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  // W11-DEL DEL-7 (REVIEW-DEL7-wire n-4, REVIEW-DEL7-landing n-3): the lane-database specs run only under
  // playwright.lane.config.ts
  testIgnore: ["lane/**"],
  grep: /@live/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: "http://192.0.2.194:8080",
    ...devices["Desktop Chrome"],
  },
});
