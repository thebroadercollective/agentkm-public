// Wave 6a Task A1c — committed @playwright/test harness.
//
// Boots two webServers: the Vite dev server (proxies API prefixes to uvicorn
// on 127.0.0.1:8000 per vite.config.ts's hardcoded proxy target — dev mode is
// used rather than `vite preview` so the harness never depends on a
// production build succeeding mid-wave, while other Wave 6a tasks are
// concurrently landing frontend code on this same tree) and uvicorn itself,
// pointed at the DISPOSABLE per-run clone (`km_e2e_pw_<pid>`) via
// KM_DATABASE_URL (never the pinned km_e2e — see e2e/global-setup.ts +
// e2e/db.ts). globalSetup creates+seeds that clone; globalTeardown drops it.
//
// The per-run DB name is chosen ONCE here (pwDsn() -> pwDbName(), memoized in
// process.env) so two concurrent `playwright test` runs get isolated clones
// and never drop each other's DB. globalSetup/globalTeardown run in this same
// process and read back the identical name.
//
// Local/self-hosted only: off-network CI cannot reach Postgres or the model
// plane (CLAUDE.md CI note) — this suite is NOT part of the
// `pytest -m "not llm"` cloud lane. Run with:
//   set -a; source /etc/km/env; set +a
//   cd frontend && npx playwright test
import path from "node:path";
import { fileURLToPath } from "node:url";

import { defineConfig, devices } from "@playwright/test";

import { pwDsn } from "./e2e/db";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");

const VITE_PORT = 4300; // distinct from the interactive dev server that may already be on 5173
// This harness binds its OWN uvicorn here with reuseExistingServer:false against a disposable
// clone. MUST NOT equal km-api.service's port (8080, vite.config.ts's default) — the Vite
// webServer below forces KM_API_PORT=API_PORT so it proxies to THIS uvicorn, never the live
// km-api service (OI-119).
const API_PORT = 8000;

export default defineConfig({
  testDir: "./e2e",
  // W11-DEL DEL-7: the lane-database specs run only under playwright.lane.config.ts (their own server and seed).
  testIgnore: ["lane/**"],
  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  // Every spec in a run shares that run's single disposable clone — no
  // intra-run parallelism until specs are DB-namespace-isolated from each
  // other. (Separate `playwright test` runs ARE isolated: each gets its own
  // per-pid clone — see the header + db.ts pwDbName.)
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  timeout: 30_000,
  use: {
    baseURL: `http://127.0.0.1:${VITE_PORT}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      // Explicit --host 127.0.0.1: Vite's default `host` resolves the
      // string "localhost" via Node's DNS, which on this host binds ONLY
      // [::1] (IPv6) — confirmed by `ss -ltnp` during A1c's build (a bare
      // `vite --port 4300` bound [::1]:4300, not 127.0.0.1:4300). `baseURL`
      // below is a literal IPv4 address, so without this flag every
      // navigation would fail with ECONNREFUSED despite Playwright's own
      // (IPv6-tolerant) readiness probe reporting the webServer "ready".
      command: `npx vite --port ${VITE_PORT} --host 127.0.0.1 --strictPort`,
      cwd: __dirname,
      port: VITE_PORT,
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
      // Force the Vite dev proxy to target THIS harness's uvicorn (API_PORT), not
      // vite.config.ts's 8080 default (the live km-api.service). Without this the harness
      // would proxy every API call to the systemd km-api and its disposable clone would go
      // untouched (OI-119).
      env: {
        ...process.env,
        KM_API_PORT: String(API_PORT),
      },
    },
    {
      command: `${path.join(REPO_ROOT, ".venv/bin/uvicorn")} km.api.app:app --host 127.0.0.1 --port ${API_PORT}`,
      cwd: REPO_ROOT,
      port: API_PORT,
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
      // KM_DATABASE_URL override is the ONLY difference from the systemd
      // km-api.service invocation — points uvicorn at the disposable clone,
      // never the pinned km_e2e. `pwDsn()` throws early (at config-load
      // time) if KM_DATABASE_URL isn't already in the environment.
      env: {
        ...process.env,
        KM_DATABASE_URL: pwDsn(),
      },
    },
  ],
});
