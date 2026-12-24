// Wave 6a Task A3 — Browse e2e: entity search landing -> entity/topic page
// (markdown, per-entity tensions, neighborhood graph) -> revision diff.
//
// Uses the harness's disposable `km_e2e_pw_<pid>` clone (e2e/global-setup.ts),
// which asserts (fail-loud, never fabricates) that the pinned `km_e2e` template
// carries AT LEAST one entity-with-page and AT LEAST one open tension — but does
// NOT guarantee those two rows are the SAME entity. This spec therefore discovers
// its target entity dynamically via the Browse search (empty query = list all,
// per GET /entities), rather than hardcoding a fixture name/id, and treats the
// per-entity tension list as present-but-possibly-empty for the discovered entity
// (a hard "the tension list has ≥1 row" assertion would coincidentally couple
// this spec to an unstated cross-fixture invariant global-setup.ts doesn't check).
// Per the task brief this file is NOT run in this pass — the orchestrator runs
// the consolidated suite at the wave gate; validated here by inspection +
// TypeScript/eslint only, plus a direct headless-chromium screenshot pass
// against the running dev server (MCP Playwright blocks localhost — see
// A3-report.md).
import type { EntityDetail, EntitySearchHit } from "../src/api/types";
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, test, trackRequests } from "./fixtures";

async function login(page: import("@playwright/test").Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);
}

test("browse -> open a seeded entity page -> tensions/graph panels render -> open a revision diff", async ({
  page,
}) => {
  const requests = trackRequests(page);
  await login(page);

  await page.getByRole("link", { name: "Browse" }).click();
  await expect(page).toHaveURL(/\/browse$/);

  // Empty-query landing list (GET /entities?limit=50, claim_count DESC per
  // Fixed interfaces) — wait for the table to populate.
  const table = page.getByRole("table", { name: "Entities" });
  await expect(table).toBeVisible();
  await expect(table.locator("tbody tr").first()).toBeVisible();

  // Browse lists EVERY entity, but only a minority have a synthesized page
  // (km_e2e's 15 pages over 105 entities) and page synthesis isn't coupled
  // to claim_count rank — the top-claim_count row is NOT guaranteed to have
  // a page (confirmed against km_e2e: the #1 row by claim_count has none).
  // Discover a page-bearing entity via the same GET /entities the UI just
  // rendered (page.request shares this browser context's session cookies),
  // then GET /entities/{id} in that order until one has page_id set — then
  // drive the actual click through the UI row for that entity, so the
  // click/navigate flow is still genuinely exercised, not bypassed.
  const hits: EntitySearchHit[] = await (await page.request.get("/entities?limit=50")).json();
  let target: { hit: EntitySearchHit; pageId: string } | undefined;
  for (const hit of hits) {
    const detail: EntityDetail = await (
      await page.request.get(`/entities/${encodeURIComponent(hit.entity_id)}`)
    ).json();
    if (detail.page_id) {
      target = { hit, pageId: detail.page_id };
      break;
    }
  }
  if (!target) {
    throw new Error(
      "no page-bearing entity found among the first 50 GET /entities results — " +
        "global-setup.ts's 'at least one entity-with-page' invariant may have broken, " +
        "or synthesis coverage regressed below the top-50-by-claim_count window",
    );
  }

  // Table columns are name/class/type/claims (Browse.tsx) so the row's
  // accessible name (Table.tsx renders it as role="button" over the whole
  // <tr>) is exactly this space-joined tuple — unique even across
  // same-name entity-resolution splits (Split-over-merge invariant) since
  // claim_count differs.
  const accessibleName = `${target.hit.canonical_name} ${target.hit.entity_class} ${target.hit.entity_type} ${target.hit.claim_count}`;
  const targetRow = page.getByRole("button", { name: accessibleName, exact: true });
  await expect(targetRow).toBeVisible();
  await targetRow.click();

  // Landed on /pages/:id — the page title (h1) is the entity's canonical_name.
  await expect(page).toHaveURL(/\/pages\/[^/]+$/);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();

  // Neighborhood graph panel mounted (EntityGraph — A4's impl or A1a's stub,
  // either way it renders inside the "Neighborhood" section without erroring).
  // Scoped to the section heading: the graph's own <title> ("Entity
  // neighborhood graph") also matches a plain getByText("Neighborhood")
  // substring search (strict-mode violation otherwise).
  await expect(page.getByRole("heading", { name: "Neighborhood" })).toBeVisible();

  // Tensions panel: either the burn-in-gated list or its explicit empty state —
  // never a blank gap (Global constraint 14, empty state required). Scoped
  // with exact:true: the entity's own synthesized markdown body can contain
  // an "Open tensions" heading (a DIFFERENT section, from synth-v1 content,
  // not this PageView.tsx panel) which a plain substring "Tensions" match
  // would also catch.
  await expect(page.getByRole("heading", { name: "Tensions", exact: true })).toBeVisible();
  const noOpenTensions = page.getByText("No open tensions");
  const tensionRow = page.getByRole("list", { name: "Per-entity tensions" }).locator("li").first();
  await expect(noOpenTensions.or(tensionRow)).toBeVisible();

  // Revision diff: the current revision's row never offers "diff vs current"
  // (it IS current) — the OLDER row(s) do when ≥2 revisions exist. Skip
  // gracefully (documented, not silently) if this page only has one revision.
  const diffLink = page.getByRole("button", { name: /diff vs current/ }).first();
  if (await diffLink.isVisible().catch(() => false)) {
    await diffLink.click();
    await expect(page).toHaveURL(/\/pages\/[^/]+\/diff\?from=\d+&to=\d+/);
    await expect(page.getByText(/^rev \d+$/).first()).toBeVisible();
  } else {
    test.info().annotations.push({
      type: "skip-reason",
      description: "discovered entity page has only one revision — no diff link to exercise",
    });
  }

  requests.assertLocalOnly();
});
