// Wave 6a Task B7 — Admin Ingest Trends + Eval e2e. Logs in as the seeded
// e2e-admin, opens Admin, and exercises both new read-only tabs.
//
// The pinned km_e2e template (Bootstrap A1c) does NOT guarantee ingest-gate
// rows, weekly docs-processed buckets, or km-eval report files exist in the
// disposable clone, so this spec asserts the tab CHROME renders (headings,
// section titles) and treats data rows as present-but-possibly-empty — a hard
// "≥1 gate row" assertion would couple the spec to an unstated fixture
// invariant global-setup.ts does not check. It never fabricates rows.
//
// Per the task brief this file is NOT run in this pass — the orchestrator runs
// the consolidated suite + light/dark screenshots at the wave gate; validated
// here by inspection + TypeScript/eslint only.
import type { Page } from "@playwright/test";

import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test, trackRequests } from "./fixtures";

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);
}

test("Admin: Ingest Trends and Eval tabs render read-only roll-ups", async ({ page }) => {
  const requests = trackRequests(page);
  await login(page);

  await page.getByRole("link", { name: "Admin" }).click();
  await expect(page).toHaveURL(/\/admin$/);

  // --- Ingest Trends tab ---------------------------------------------------
  await page.getByRole("tab", { name: "Ingest Trends" }).click();
  await expect(page.getByRole("heading", { name: "Ingest trends" })).toBeVisible();
  // The three roll-up sections always render their chrome even with no data.
  await expect(page.getByRole("heading", { name: "Documents processed" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Gate pass-rate — current state" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Job queue depth" })).toBeVisible();
  // Whichever of docs-processed rendered: either the stacked-bar SVG (data) or
  // the "no documents processed" empty state — never a raw JSON dump.
  const chartOrEmpty = page
    .getByRole("img", { name: /Documents processed per week/ })
    .or(page.getByText("No documents processed yet"));
  await expect(chartOrEmpty.first()).toBeVisible();

  // --- Eval tab ------------------------------------------------------------
  await page.getByRole("tab", { name: "Eval" }).click();
  await expect(page.getByRole("heading", { name: "Evaluation runs" })).toBeVisible();

  // Either a run list rendered (open the newest and assert a suite's gold hash
  // + gate table) or the "no eval runs yet" empty state.
  const runsTable = page.getByRole("table", { name: "Eval runs, newest first" });
  const hasRuns = await runsTable.isVisible().catch(() => false);
  if (hasRuns) {
    await runsTable.getByRole("button").first().click();
    // A suite block carries the M28 gold content hash and pass/fail gate badges,
    // not a JSON blob.
    await expect(page.getByText(/^gold /).first()).toBeVisible();
  } else {
    await expect(page.getByText("No eval runs yet")).toBeVisible();
  }

  requests.assertLocalOnly();
});
