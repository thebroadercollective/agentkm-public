// W11-DEL DEL-7 — the LANE-DATABASE e2e harness (BRIEF-DEL7-WIRE; REVIEW-DEL7-code section 7, H-1 .. H-5): the admin's
// document removal and "source removed" end to end, against a km_test* lane database, never km, km_personal or the
// km_e2e template (TST.01). ONE server: this checkout's API (tests/support/lane_e2e_api.py serve: the code under src/,
// its three removal seams switched by <run-root>/levers.json, no model plane) serving this checkout's BUILT SPA, so run
// `npm run build` first. globalSetup seeds synthetic rows; globalTeardown removes them and fails the run unless every km
// table's row count is back. The specs run only under this config (e2e/lane/*.spec.ts skip without its marker, and
// playwright.config.ts ignores e2e/lane/).
//
//   set -a; . /etc/km/env; set +a; export KM_DATABASE_URL="${KM_DATABASE_URL%/km}/km_test_<lane>"
//   npm run build && KM_E2E_LANE_RUN_ROOT=<new absolute dir> npx playwright test --config playwright.lane.config.ts
//
// A heavy step on its database (BG.02): run it through scripts/records/heavy_run.py --db km_test_<lane>.
import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

import { REPO_ROOT, laneEnv } from "./e2e/lane/harness";

const lane = laneEnv();
// The lane specs run only under this config.
process.env.KM_E2E_LANE_HARNESS = "1";

export default defineConfig({
  testDir: "./e2e/lane",
  testMatch: /\.spec\.ts$/,
  globalSetup: "./e2e/lane/global-setup.ts",
  globalTeardown: "./e2e/lane/global-teardown.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  outputDir: path.join(lane.runRoot, "local-only", "test-results"),
  reporter: [["list"], ["json", { outputFile: path.join(lane.runRoot, "report.json") }]],
  use: {
    baseURL: `http://127.0.0.1:${lane.port}`,
    ...devices["Desktop Chrome"],
    actionTimeout: 15_000,
    trace: "off",
    screenshot: "off",
    video: "off",
  },
  webServer: {
    command:
      `${lane.python} -m tests.support.lane_e2e_api serve` +
      ` --run-root ${lane.runRoot} --port ${lane.port}`,
    cwd: REPO_ROOT,
    url: `http://127.0.0.1:${lane.port}/healthz`,
    reuseExistingServer: false,
    timeout: 90_000,
    stdout: "pipe",
    stderr: "pipe",
    env: lane.pyEnv as Record<string, string>,
  },
});
