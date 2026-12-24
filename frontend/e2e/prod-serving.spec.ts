// OI-221 (session 37) — production serving shape, driven by a REAL browser.
//
// Every other spec goes through the Vite dev server (port 4300); this one hits
// the harness's uvicorn (API_PORT 8000) DIRECTLY, which is the production shape:
// km.api.spa.SPAMiddleware serving frontend/dist (built) + the API on one origin.
// It proves in a browser what the unit tests prove in-process, plus the one thing
// only a browser exercises end-to-end: a deep-link NAVIGATION to a path that
// byte-collides with an API route renders the app shell (the login screen for an
// unauthenticated visitor), not a JSON 401 body.
//
// Requires `npm run build` to have produced frontend/dist (the harness does not
// build it; the spec fails loud with a 503 assertion message if dist is missing).
// Two run modes:
//  * @live subset (playwright.live.config.ts): unauthenticated surface against the
//    DEPLOYED km-api on :8080 — runnable today, no fixture, no credentials.
//  * full-harness run (playwright.config.ts): adds the login round-trip against the
//    harness uvicorn on :8000 — BLOCKED until the km_e2e template fixture is
//    rebuilt (known-empty, CLAUDE.md; the whole e2e suite shares that blocker).
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test } from "./fixtures";

const PROD = process.env.KM_PROD_ORIGIN ?? "http://127.0.0.1:8000";

test("@live deep-link navigation to an API-colliding path renders the SPA shell", async ({
  page,
  baseURL,
}) => {
  const origin = baseURL ?? PROD;
  // /pages/<uuid> is BOTH an SPA route and GET /pages/{page_id} — the collision
  // the Accept-based middleware exists for. Unauthenticated → app shell → /login.
  const resp = await page.goto(`${origin}/pages/00000000-0000-0000-0000-000000000000`);
  expect(resp?.status(), "navigation must serve the shell, never a JSON 401/503").toBe(200);
  expect(resp?.headers()["content-type"]).toContain("text/html");
  await expect(page).toHaveURL(/\/login$/); // App.tsx redirects unauthenticated visitors
  await expect(page.getByLabel("Username")).toBeVisible();
});

test("full login round-trip on the production origin", async ({ page }) => {
  await page.goto(`${PROD}/login`);
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);
  await expect(page.getByRole("link", { name: "Ask" })).toBeVisible();
});

test("@live hashed assets served immutable; docs surface disabled", async ({
  page,
  request,
  baseURL,
}) => {
  const PROD = baseURL ?? "http://127.0.0.1:8000";
  await page.goto(`${PROD}/`);
  // The shell loaded its own JS from /assets — find one real asset request.
  const asset = await page.evaluate(() => {
    const s = document.querySelector('script[src^="/assets/"]');
    return s?.getAttribute("src") ?? null;
  });
  expect(asset, "index.html must reference /assets/*").not.toBeNull();
  const asset_resp = await request.get(`${PROD}${asset}`);
  expect(asset_resp.status()).toBe(200);
  expect(asset_resp.headers()["cache-control"]).toBe("public, max-age=31536000, immutable");

  for (const path of ["/docs", "/redoc", "/openapi.json"]) {
    const r = await request.get(`${PROD}${path}`);
    expect(r.status(), `${path} must be disabled on the LAN surface`).toBe(404);
  }
});
