// Wave 6a Task A7 — Ask polish e2e: the composer's mechanical "> ⚖
// Conflicting sources:" callout (OI-27a, TENSION_CALLOUT_PREFIX in
// src/km/retrieval/post_checks.py) renders as a styled TensionCallout, a GFM
// pipe table renders via the shared Markdown renderer, and a citation chip
// resolves its span through GET /chunks/{id}/view (CitationRail).
//
// Uses the harness's /ask SSE stub (e2e/fixtures.ts::stubAsk) with a canned
// markdown answer built to exercise the exact mechanical callout shape;
// /chunks/{id}/view is stubbed locally here since stubAsk doesn't own that
// endpoint. Per the task brief this file is NOT run in this pass (model
// endpoints are down during the build — see e2e/fixtures.ts header); it is
// validated by inspection + a direct headless-chromium screenshot pass
// against the running dev server instead (MCP Playwright blocks localhost).
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, stubAsk, test, trackRequests } from "./fixtures";

const TENSION_TABLE_MARKDOWN = [
  "Grade VT6 has a documented yield strength. [1]",
  "",
  "> ⚖ **Conflicting sources:** yield strength",
  "> - **350 MPa** — ГОСТ 380-2005, authority tier 1, 2020-01-01 [[claim:c-1]]",
  "> - **400 MPa** — internal memo, authority tier 3 [[claim:c-2]]",
  "",
  "Certified values by grade: [2]",
  "",
  "| Grade | Yield |",
  "| --- | ---: |",
  "| VT6 | 350 MPa |",
  "| VT14 | 900 MPa |",
].join("\n");

async function loginAndAsk(page: import("@playwright/test").Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);

  const queryBox = page.getByPlaceholder(/Ask the corpus/);
  await queryBox.fill("what is the yield strength of VT6?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

test.describe("Ask polish (OI-27a tension callout + GFM table + citation rail)", () => {
  test("renders a styled ⚖ callout and a GFM table, not raw markdown text", async ({ page }) => {
    const requests = trackRequests(page);
    await stubAsk(page, {
      markdown: TENSION_TABLE_MARKDOWN,
      citations: [
        {
          cite_id: 1,
          chunk_id: "chunk-1",
          doc_id: "doc-1",
          doc_title: "GOST 380-2005",
          page: 12,
          char_start: 0,
          char_end: 40,
          visual: false,
        },
        {
          cite_id: 2,
          chunk_id: "chunk-2",
          doc_id: "doc-2",
          doc_title: "Certified grade table",
          page: 3,
          char_start: 0,
          char_end: 20,
          visual: false,
        },
      ],
    });
    await page.route("**/chunks/chunk-1/view", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          text: "before HIGHLIGHT after",
          char_start: 7,
          char_end: 16,
          doc_id: "doc-1",
          doc_title: "GOST 380-2005",
          page: 12,
          language: "ru",
          visual: false,
          page_image_url: null,
        }),
      });
    });

    await loginAndAsk(page);

    // ⚖ callout: styled, not raw "> ⚖" blockquote text. Scope to the
    // TensionCallout's own aria-label ("Conflicting sources", set by
    // src/components/TensionCallout.tsx) since "350 MPa" also appears
    // verbatim in the GFM table cell below (strict-mode locator would
    // otherwise resolve to 2 elements).
    const callout = page.getByLabel("Conflicting sources");
    await expect(callout.getByText("Conflicting sources:")).toBeVisible();
    await expect(callout.getByText("350 MPa")).toBeVisible();
    await expect(callout.getByText("[[claim:c-1]]")).toBeVisible();
    await expect(page.getByText(/^>\s*⚖/)).toHaveCount(0);

    // GFM table.
    const table = page.locator("table");
    await expect(table).toBeVisible();
    await expect(table.getByRole("columnheader", { name: "Grade" })).toBeVisible();
    await expect(table.getByText("VT14")).toBeVisible();

    // Citation chip -> resolves + highlights the span. Scope to the
    // CitationRail's own aside[aria-label="Citations"] (src/components/
    // CitationRail.tsx) since the inline "[1]" marker in the answer body is
    // ALSO an accessible-name-matching button (strict-mode locator would
    // otherwise resolve to 2 elements).
    await page.getByLabel("Citations").getByRole("button", { name: /^\[1\]/ }).click();
    await expect(page.locator("mark", { hasText: "HIGHLIGHT" })).toBeVisible();

    requests.assertLocalOnly();
  });

  test("light + dark screenshots", async ({ page }) => {
    await stubAsk(page, { markdown: TENSION_TABLE_MARKDOWN, citations: [] });
    await loginAndAsk(page);
    await expect(page.getByText("Conflicting sources:")).toBeVisible();

    await page.emulateMedia({ colorScheme: "light" });
    await page.screenshot({ path: "test-results/ask-tension-table-light.png", fullPage: true });

    await page.emulateMedia({ colorScheme: "dark" });
    await page.screenshot({ path: "test-results/ask-tension-table-dark.png", fullPage: true });
  });
});
