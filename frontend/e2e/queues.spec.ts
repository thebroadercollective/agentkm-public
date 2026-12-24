// Wave 6a Task A6 — Queues UX e2e. Logs in as the seeded e2e-admin, opens the
// Review queue, switches to the page_diff tab (km_e2e plants an open
// kind='page_diff' item — see e2e/global-setup.ts's assertSeedRows), previews
// it, and exercises keep-prior (M4's "publish-new-revision a/enter / keep-prior
// s" — keep-prior is the branch that works regardless of the seeded item's
// basis, lint or diff_gate, so it's the reliable one to assert against a
// fixture whose exact basis this suite does not control).
//
// Runs against the DISPOSABLE per-run clone (playwright.config.ts webServer +
// e2e/global-setup.ts) — never the pinned km_e2e (Bootstrap A1c contract).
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

test("Review queue: page_diff tab renders a preview and keep-prior closes the item", async ({
  page,
}) => {
  const requests = trackRequests(page);
  await login(page);

  await page.getByRole("link", { name: "Review" }).click();
  await expect(page).toHaveURL(/\/review$/);
  await expect(page.getByRole("heading", { name: "Review queue" })).toBeVisible();

  // Switch to the page_diff tab (M4: the 5th review kind).
  const pageDiffTab = page.getByRole("tab", { name: /page_diff/ });
  await expect(pageDiffTab).toBeVisible();
  await pageDiffTab.click();

  // The seeded open page_diff item is now the sole/first row and gets
  // auto-focused (cursor resets to 0 on the tab switch) — its rich preview
  // (not a raw JSON dump) should render: either the side-by-side diff
  // artefact (diff_gate basis) or the lint-basis "no revision" remedy
  // message (D-IMPL-56), never a `JSON.stringify` blob.
  const detail = page.locator("aside");
  await expect(detail.getByRole("button", { name: "Keep prior" })).toBeVisible();
  await expect(detail.locator("pre", { hasText: /^\{/ })).toHaveCount(0); // no raw JSON preview

  // Exercise keep-prior (M4: `s`/click keep-prior; works for both bases —
  // the reliable one to assert here since this suite doesn't control which
  // basis the seeded fixture item carries).
  const rowCountBefore = await page.getByRole("row").count();
  await detail.getByRole("button", { name: "Keep prior" }).click();

  // The item leaves the open queue: either the row count drops, or (if it
  // was the only page_diff row) the empty-state placeholder appears.
  await expect(async () => {
    const rowCountAfter = await page.getByRole("row").count();
    const emptyVisible = await page.getByText(/No open items/).isVisible().catch(() => false);
    expect(rowCountAfter < rowCountBefore || emptyVisible).toBe(true);
  }).toPass({ timeout: 10_000 });

  requests.assertLocalOnly();
});
