// OI-214 (session 53) — the FR-R7 BROWSER leg: a real-browser drive of
// /inspector/:traceId and ProbeForm against LIVE data on the deployed km-api.
//
// Runs under playwright.live.config.ts (@live grep, baseURL = the deployed
// km-api). Unlike the other @live specs this one AUTHENTICATES, so it is
// guarded on env and self-skips when the live credentials / trace are absent:
//   KM_LIVE_USER / KM_LIVE_PASSWORD  — a real km.users account
//   KM_S53_TRACE_ID                  — a trace that exists in km.retrieval_traces
//   KM_S53_SHOTS_DIR                 — where to save the evidence screenshots
// Zero DB writes beyond the login session row.
import { expect, test } from "@playwright/test";

const USER = process.env.KM_LIVE_USER;
const PASSWORD = process.env.KM_LIVE_PASSWORD;
const TRACE_ID = process.env.KM_S53_TRACE_ID;
const SHOTS = process.env.KM_S53_SHOTS_DIR ?? "test-results/s53";

test.describe("@live OI-214 retrieval inspector browser leg", () => {
  test.skip(
    !USER || !PASSWORD || !TRACE_ID,
    "needs KM_LIVE_USER / KM_LIVE_PASSWORD / KM_S53_TRACE_ID",
  );

  test.beforeEach(async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Username").fill(USER!);
    await page.getByLabel("Password").fill(PASSWORD!);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/ask$/);
  });

  test("inspector renders every FR-R7 element for a live trace", async ({ page }) => {
    await page.goto(`/inspector/${TRACE_ID}`);
    await expect(page.getByRole("heading", { name: "Retrieval inspector" })).toBeVisible();

    // FR-R7 sections (TraceTables.tsx): Router, Arms, Fusion, Rerank, Cutoff & session.
    for (const section of ["Router", "Arms", "Fusion", "Rerank", "Cutoff & session"]) {
      await expect(page.getByRole("heading", { name: section, exact: true })).toBeVisible();
    }

    // The unvirtualized below-cutoff table (the OI-214 named concern): the heading
    // announces its count; the table must actually hold that many rendered rows.
    const belowHeading = page.getByRole("heading", { name: /^Below cutoff \(\d+\)$/ });
    await expect(belowHeading).toBeVisible();
    const headingText = (await belowHeading.textContent()) ?? "";
    const announced = Number(/\((\d+)\)/.exec(headingText)?.[1] ?? "-1");
    expect(announced).toBeGreaterThan(0);
    const belowRows = page
      .getByRole("table", { name: "Fused — below cutoff" })
      .locator("tbody tr");
    await expect(belowRows).toHaveCount(announced);
    // Scroll through it — rendering ~140 unvirtualized rows is exactly what the
    // row is worried about; reaching the last row proves they all rendered.
    await belowRows.last().scrollIntoViewIfNeeded();
    await expect(belowRows.last()).toBeVisible();

    // Rerank table present with rows.
    const rerankRows = page.getByRole("table", { name: "Rerank scores" }).locator("tbody tr");
    expect(await rerankRows.count()).toBeGreaterThan(0);

    await page.screenshot({ path: `${SHOTS}/inspector-full.png`, fullPage: true });
  });

  test("ProbeForm drives a live probe end-to-end", async ({ page }) => {
    await page.goto(`/inspector/${TRACE_ID}`);
    await expect(page.getByRole("heading", { name: "Retrieval inspector" })).toBeVisible();

    const search = page.getByPlaceholder("Search documents…");
    await search.fill("interim-clinical");
    // Typeahead hit → pick it.
    const hit = page.getByRole("button", { name: /interim-clinical-considerations/ }).first();
    await hit.click();
    await expect(page.getByText(/interim-clinical-considerations\.pdf \(active\)/)).toBeVisible();

    await page.getByRole("button", { name: "Probe", exact: true }).click();
    // The explanation is deterministic English lines from probe.build_explanation.
    await expect(page.getByText(/Document status is 'active' \(eligible for retrieval\)\./)).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByText(/Rerank score/)).toBeVisible();

    await page.screenshot({ path: `${SHOTS}/probe-form.png`, fullPage: true });
  });
});
