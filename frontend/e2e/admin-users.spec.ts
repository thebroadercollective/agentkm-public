// Wave 6a Task B9 — Users / Roles admin tab e2e (disposable DB).
//
// e2e/global-setup.ts seeds exactly ONE user into the per-run clone — the
// login user `e2e-admin`, created via `km users create --role admin
// --can-adjudicate` — so the roster has a single row that starts WITH the
// tension-adjudication capability. This spec drives the real backend
// (users.py GET/POST /admin/users — no model dependency, hermetic by
// construction) through a full round-trip: revoke the capability, confirm the
// row reflects it, then grant it back so the fixture is left as found.
//
// Not run in this task's slice — the orchestrator runs the Playwright suite at
// the wave's final gate (see the wave plan's combined gate). Kept green by
// construction against the seeded clone.
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test, trackRequests } from "./fixtures";

test("grant/revoke can_adjudicate round-trips and is reflected in the roster", async ({ page }) => {
  const requests = trackRequests(page);

  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);

  // Admin nav → Users tab.
  await page.getByRole("link", { name: "Admin" }).click();
  await expect(page).toHaveURL(/\/admin$/);
  await page.getByRole("tab", { name: "Users" }).click();

  const table = page.getByRole("table", { name: "Users" });
  const row = table.locator("tbody tr", { hasText: E2E_LOGIN_DISPLAY });
  await expect(row).toBeVisible();
  // The seeded login user starts WITH the capability.
  await expect(row.getByText("Can adjudicate")).toBeVisible();

  // --- Revoke (required audit note via the confirm dialog) ---------------
  await row.getByRole("button", { name: "Revoke" }).click();
  const revokeDialog = page.getByRole("dialog", { name: "Revoke adjudication" });
  await expect(revokeDialog).toBeVisible();
  await expect(revokeDialog.getByText(/recorded in the audit log/i)).toBeVisible();
  await revokeDialog.getByLabel("Audit note").fill("e2e: stepping down from review duty");
  await revokeDialog.getByRole("button", { name: "Revoke" }).click();

  await expect(revokeDialog).not.toBeVisible();
  await expect(page.getByText(/Revoked tension adjudication from/)).toBeVisible();
  await expect(row.getByText("Not granted")).toBeVisible();
  await expect(row.getByText("Can adjudicate")).toHaveCount(0);

  // --- Grant it back (leave the fixture as found) -----------------------
  await row.getByRole("button", { name: "Grant" }).click();
  const grantDialog = page.getByRole("dialog", { name: "Grant adjudication" });
  await expect(grantDialog).toBeVisible();
  await grantDialog.getByLabel("Audit note").fill("e2e: restoring capability");
  await grantDialog.getByRole("button", { name: "Grant" }).click();

  await expect(grantDialog).not.toBeVisible();
  await expect(page.getByText(/Granted tension adjudication to/)).toBeVisible();
  await expect(row.getByText("Can adjudicate")).toBeVisible();

  requests.assertLocalOnly();
});
