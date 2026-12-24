// Wave 6a Task B8 — Admin Thresholds editor + Reports (weekly + burn-in) e2e.
//
// Runs against the disposable e2e clone (global-setup.ts seeds the e2e-admin
// login + an open tension; km.config rows come from the km_e2e fixture, seeded
// from km.toml). Two flows, both against the REAL backend (no model dependency
// on either path — config edits and report generation never call LiteLLM, so
// this is hermetic by construction; nothing to stub):
//
//   1. Thresholds: edit a config value through the audited PUT route and confirm
//      it PERSISTS across a fresh GET /admin/config (source flips to "edited").
//   2. Reports: generate a weekly report and see the four FR-A3 items render;
//      confirm the burn-in panel surfaces the ≥70% precision gate.
import { type Page } from "@playwright/test";

import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test, trackRequests } from "./fixtures";

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);
}

async function openThresholds(page: Page): Promise<void> {
  await page.getByRole("link", { name: "Admin" }).click();
  await expect(page).toHaveURL(/\/admin$/);
  await page.getByRole("tab", { name: "Thresholds" }).click();
}

test("edit a threshold and see it persist across a reload", async ({ page }) => {
  const requests = trackRequests(page);
  await login(page);
  await openThresholds(page);

  const table = page.getByRole("table", { name: "Admin-editable config" });
  const firstRow = table.locator("tbody tr").first();
  await expect(firstRow).toBeVisible();
  // The key uniquely identifies this row after a reload (order is stable — the
  // backend ORDERs by key).
  const key = (await firstRow.locator("code").first().innerText()).trim();
  expect(key.length).toBeGreaterThan(0);

  // Open the editor, add the REQUIRED change note, keep the prefilled (valid)
  // value, and save. Re-submitting the current value is a valid write that still
  // stamps updated_by and flips source db-side — enough to prove the audited
  // round-trip without guessing the key's type/range.
  await firstRow.getByRole("button", { name: /Edit/ }).click();
  const dialog = page.getByRole("dialog", { name: /Edit / });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Change note").fill("e2e: confirm the audited edit round-trip");
  await dialog.getByRole("button", { name: /Save and audit/ }).click();
  await expect(dialog).not.toBeVisible();
  // Scope to the success StatusLine's unique "Saved <key>" prefix — the lede
  // paragraph also contains "recorded in the audit log", which would trip
  // Playwright strict mode.
  await expect(
    page.getByText(new RegExp(`Saved ${key.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&")}`)),
  ).toBeVisible();

  // Persistence: reload -> fresh GET /admin/config -> the row now reads "edited".
  await page.reload();
  await page.getByRole("tab", { name: "Thresholds" }).click();
  const reloadedRow = page
    .getByRole("table", { name: "Admin-editable config" })
    .locator("tbody tr", {
      hasText: key,
    });
  await expect(reloadedRow.getByText("edited")).toBeVisible();

  requests.assertLocalOnly();
});

test("generate a weekly report and view the four FR-A3 items + burn-in gate", async ({ page }) => {
  const requests = trackRequests(page);
  await login(page);
  await page.getByRole("link", { name: "Admin" }).click();
  await page.getByRole("tab", { name: "Reports" }).click();

  // Burn-in panel renders the ≥70% gate on mount.
  await expect(page.getByText(/gate/).first()).toBeVisible();

  // Generate a report -> the four FR-A3 items render below.
  await page.getByRole("button", { name: /Generate now/ }).click();
  await expect(page.getByText("Documents processed")).toBeVisible();
  await expect(page.getByText("Gate pass rate")).toBeVisible();
  await expect(page.getByText("Queue depths")).toBeVisible();
  await expect(page.getByText(/Tension precision/)).toBeVisible();

  requests.assertLocalOnly();
});
