// Wave 6a Task A5 — Tensions dashboard e2e (disposable DB, e2e/global-setup.ts
// asserts at least one status='open' tension exists in the seeded clone).
//
// Adjudicates the seeded open tension end-to-end: expand -> acknowledge ->
// resolve (rationale + citation via the Modal form) -> confirm it has left
// the status=open filtered list. Exercises the real backend (tensions.py's
// acknowledge/resolve routes), not a network stub — unlike smoke.spec.ts's
// /ask stub, adjudication has no model dependency so there is nothing to
// stub here (hermetic by construction: no LiteLLM/km-generate call on this
// path).
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test, trackRequests } from "./fixtures";

test("adjudicate a seeded tension: acknowledge -> resolve -> leaves the open list", async ({
  page,
}) => {
  const requests = trackRequests(page);

  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);

  await page.getByRole("link", { name: "Tensions" }).click();
  await expect(page).toHaveURL(/\/tensions$/);

  // Filter to status=open — global-setup.ts guarantees at least one such row.
  await page.getByLabel("status").selectOption("open");
  const table = page.getByRole("table", { name: "Tensions" });
  const firstRow = table.locator("tbody tr").first();
  await expect(firstRow).toBeVisible();
  // Capture the rationale text as this tension's identifier (tension_id is
  // not rendered in the UI) so we can confirm its ABSENCE later.
  const rationale = (await firstRow.locator("td").nth(6).innerText()).trim();
  expect(rationale.length).toBeGreaterThan(0);

  // Expand -> the adjudication action bar renders (accordion: single row).
  await firstRow.getByRole("button", { name: "▸" }).click();
  await expect(page.getByRole("button", { name: /Acknowledge/ })).toBeVisible();

  // Acknowledge. Tensions.tsx's runVerb reloads under the CURRENT (still
  // status=open) filter on settle ("a full reload follows every action so
  // filtered-out rows disappear" — Tensions.tsx's own header comment), and
  // acknowledge moves this tension's status away from "open", so the row
  // leaves the status=open list immediately here, not "on the next filter
  // change".
  await page.getByRole("button", { name: /Acknowledge/ }).click();
  await expect(page.getByText("Acknowledge succeeded.")).toBeVisible();
  await expect(page.getByText(rationale)).not.toBeVisible();

  // Switch the filter to surface acknowledged tensions and re-find this one
  // by its rationale text. Its expandedPoles entry is component state that
  // survives the status-filter reload (Tensions.tsx doesn't clear it), so
  // the row commonly reappears already expanded; fall back to re-expanding
  // it if not.
  await page.getByLabel("status").selectOption("acknowledged");
  const rowAfterAck = table.locator("tbody tr", { hasText: rationale });
  await expect(rowAfterAck.first()).toBeVisible();
  if (!(await page.getByRole("button", { name: /Resolve…/ }).isVisible())) {
    await rowAfterAck.getByRole("button", { name: /[▸▾]/ }).first().click();
  }
  await expect(page.getByRole("button", { name: /Resolve…/ })).toBeVisible();

  // Resolve: rationale + citation via the Modal form.
  await page.getByRole("button", { name: /Resolve…/ }).click();
  const dialog = page.getByRole("dialog", { name: "Resolve tension" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Rationale").fill("Spec supersedes the field observation (e2e).");
  await dialog.getByLabel("Citation").fill("GOST 12.2-2021 §4.3 (e2e)");
  await dialog.getByRole("button", { name: "Resolve" }).click();
  await expect(dialog).not.toBeVisible();
  await expect(page.getByText("Tension resolved.")).toBeVisible();

  // Confirm terminal state: the now-resolved tension is absent from the
  // status=open list (filter is currently "acknowledged", so this is a real
  // filter change, not a no-op).
  await page.getByLabel("status").selectOption("open");
  await expect(page.getByText(rationale)).not.toBeVisible();

  requests.assertLocalOnly();
});
