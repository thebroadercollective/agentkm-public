/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Pinned API prefixes (Wave 3b plan, Task 5): everything the backend serves is
// proxied to uvicorn in dev. Browser page navigations (Accept: text/html) are
// bypassed so SPA routes like /admin still render the app, while fetch/XHR and
// image/SSE requests under the same prefixes reach the backend.
// Wave 6a Task A1b extends this list per the plan's Bootstrap section:
// "API_PREFIXES += /pages, /entities, /tensions, /review, /reports, /eval
// (/admin already covers /admin/*; /review is required for page_diff
// publish/keep — OI-27b)". Note /reports and /eval overlap the endpoints
// actually pinned under /admin/reports/* and /admin/eval/* in "Fixed
// interfaces" — added anyway, as pinned; harmless (redundant proxy match).
// E7 adds "/api" — the health + disagreement endpoints are named `/api/health`
// and `/api/adjudication/disagreements` in the E7 design (§1.1, §2), i.e. they
// do NOT sit under the `/admin` prefix the rest of the admin surface uses.
const API_PREFIXES = [
  "/auth",
  "/api",
  "/ask",
  "/traces",
  "/probe",
  "/admin",
  "/documents",
  "/chunks",
  "/derived",
  "/pages",
  "/entities",
  "/tensions",
  "/review",
  "/reports",
  "/eval",
  // Session 138 lane L-B: saved answers (B3) and the km-verify second opinion (B8).
  "/saved",
  "/answers",
  // Session 141 integration I5 (R-141-1, conversational Ask): GET/PATCH /conversations* + the Markdown export.
  "/conversations",
  // Session 142 lane pus-api (Personal User Stores, CONTRACTS C-C 3.1): the always-personal family /me/store/*
  // (uploads, the user's own list, the personal page image). Twin of km.api.spa.API_PREFIXES (test-pinned equal).
  "/me",
];

// Proxy target port. Default 8080 matches deploy/systemd/km-api.service (127.0.0.1:8080) so
// `npm run dev` reaches a systemd-managed km-api with no env fiddling. The Playwright harness
// (playwright.config.ts) OVERRIDES KM_API_PORT because it launches its OWN uvicorn on 8000
// against a disposable per-run clone (reuseExistingServer:false) and must never proxy to the
// live km-api service. To point dev at a manually-run backend on another port, set KM_API_PORT.
// (OI-119. NOTE: process.env is not statically type-checked here — tsconfig include is ["src"],
// no @types/node — the port contract is guarded by tests/unit/deploy/test_systemd_units.py.)
const API_PORT = Number(process.env.KM_API_PORT ?? 8080);

const proxy = Object.fromEntries(
  API_PREFIXES.map((prefix) => [
    prefix,
    {
      target: `http://127.0.0.1:${API_PORT}`,
      changeOrigin: false,
      bypass(req: { headers: Record<string, string | string[] | undefined> }) {
        const accept = req.headers["accept"];
        const acceptStr = Array.isArray(accept) ? accept.join(",") : (accept ?? "");
        // Top-level document navigation -> serve the SPA instead of proxying.
        if (acceptStr.includes("text/html")) return "/index.html";
        return undefined;
      },
    },
  ]),
);

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  test: {
    environment: "jsdom",
    globals: false,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
