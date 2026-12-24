// Wave 6b Phase 1 Task 1H — page_diff review delegation e2e (M9 amendment,
// addendum D-IMPL-66: page_diff publish/keep + topic-touch are now
// `require_reviewer`, role='admin' OR can_adjudicate).
//
// Seeds its OWN non-admin reviewer user (role='user', can_adjudicate=true) and
// its OWN independent entity/page/page_revisions/review_items row into the
// same disposable per-run clone the rest of this suite uses (playwright.config.ts
// + e2e/global-setup.ts — never the pinned km_e2e). A dedicated seed (rather
// than reusing e2e/global-setup.ts's shared page_diff item) keeps this spec
// independent of `queues.spec.ts`'s consumption of that shared item and of
// test execution order — no fixture races either way. Nothing needs
// after-the-fact teardown: the whole disposable clone is dropped by
// e2e/global-teardown.ts at the end of the run.
//
// Proves the FULL delegated path end-to-end against the real backend (no
// stubbing — page_diff keep-prior has no model/LLM dependency, so this is
// hermetic by construction, like tensions.spec.ts):
//   1. A non-admin can_adjudicate reviewer logs in and sees the Review nav
//      link (App.tsx: isReviewer-gated, no longer isAdmin-only).
//   2. The Review view scopes to "Page reviews" — no kind-tab bar (only one
//      implicit kind: page_diff), per Review.tsx's `isAdmin={false}` prop path.
//   3. The seeded page_diff item is visible and actionable: publish the
//      flagged revision (the reviewer-grantable surface this task delegates).
//   4. The publish succeeds (200, not 403) and the item leaves the open queue.
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { pwDsn } from "./db";
import { expect, test, trackRequests } from "./fixtures";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "..", "..");
const KM_CLI = path.join(REPO_ROOT, ".venv", "bin", "km");

const REVIEWER_DISPLAY = "e2e-pagediff-reviewer";
const REVIEWER_PASSWORD = "E2e-Reviewer-Passw0rd!";

/** Runs `sql` against the disposable clone as the ordinary `km` role (no sudo
 * — plain DML, mirrors e2e/global-setup.ts's `psqlQuery`) and returns the
 * trimmed, `-tA -q` (tuples-only, unaligned, quiet) stdout. `-q` matters here:
 * without it psql echoes a command tag ("BEGIN", "INSERT 0 1", "COMMIT") for
 * EVERY statement in addition to any `RETURNING` tuple, which would corrupt a
 * multi-statement script's captured output (verified empirically against the
 * dev DB — `-tA` alone still prints those tags; `-q` suppresses them and
 * leaves only the `RETURNING`/`SELECT` tuples). */
function psqlQuery(sql: string): string {
  return execFileSync("psql", [pwDsn(), "-v", "ON_ERROR_STOP=1", "-tA", "-q"], {
    input: sql,
    encoding: "utf-8",
    stdio: ["pipe", "pipe", "pipe"],
  }).trim();
}

function seedReviewer(): void {
  execFileSync(
    KM_CLI,
    ["users", "create", REVIEWER_DISPLAY, "--role", "user", "--can-adjudicate", "--password-stdin"],
    {
      input: `${REVIEWER_PASSWORD}\n`,
      env: { ...process.env, KM_DATABASE_URL: pwDsn() },
      stdio: ["pipe", "pipe", "pipe"],
    },
  );
}

/** entity -> page (rev1 published, rev2 diff-gate-flagged) -> an open
 * kind='page_diff' review_items row targeting rev2. Independent of
 * e2e/global-setup.ts's shared seed row (own entity/page ids). Every
 * intermediate id is captured into a psql variable via `\gset` (suppressing
 * its own tuple output) so the ONLY thing printed — under `-q` — is the final
 * (non-`\gset`) `RETURNING item_id`. */
function seedPageDiffItem(): string {
  const itemId = psqlQuery(`
    BEGIN;
    INSERT INTO km.entities (canonical_name, entity_class, entity_type, status, claim_count)
      VALUES ('E2E T1H Delegated Entity', 'instance', 'thing', 'active', 0)
      RETURNING entity_id \\gset ent_
    INSERT INTO km.pages (kind, entity_id, current_rev)
      VALUES ('entity', :'ent_entity_id', 1) RETURNING page_id \\gset pg_
    INSERT INTO km.page_revisions
        (page_id, rev, markdown, claim_set_hash, generator_version, diff_flagged)
      VALUES (:'pg_page_id', 1,
        '# E2E T1H\n\n> _interpretive_\n\noriginal line\n',
        'e2e-t1h-hash-rev1', 'e2e-t1h-v1', false);
    INSERT INTO km.page_revisions
        (page_id, rev, markdown, claim_set_hash, generator_version, diff_flagged)
      VALUES (:'pg_page_id', 2,
        '# E2E T1H\n\n> _interpretive_\n\nupdated line\nnew line\n',
        'e2e-t1h-hash-rev2', 'e2e-t1h-v1', true);
    INSERT INTO km.review_items (kind, ref, impact)
      VALUES ('page_diff', jsonb_build_object(
          'basis', 'diff_gate',
          'claim_set_hash', 'e2e-t1h-hash-rev2',
          'page_id', :'pg_page_id',
          'kind', 'entity',
          'entity_id', :'ent_entity_id',
          'topic_slug', null
        ), 4.0)
      RETURNING item_id;
    COMMIT;
  `);
  if (!itemId) {
    throw new Error("[e2e/page-diff-delegation] seedPageDiffItem produced no item_id");
  }
  return itemId;
}

test.beforeAll(() => {
  seedReviewer();
  seedPageDiffItem();
});

test("a delegated (non-admin) reviewer can reach and publish a page_diff", async ({ page }) => {
  const requests = trackRequests(page);

  await page.goto("/login");
  await page.getByLabel("Username").fill(REVIEWER_DISPLAY);
  await page.getByLabel("Password").fill(REVIEWER_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);

  // M9 amendment (D-IMPL-66): Review is now reviewer-gated (isReviewer), not
  // admin-only — a non-admin can_adjudicate reviewer sees the nav link.
  const reviewLink = page.getByRole("link", { name: "Review" });
  await expect(reviewLink).toBeVisible();
  // Least-privilege check: the genuinely admin-only surface stays hidden.
  await expect(page.getByRole("link", { name: "Admin" })).not.toBeVisible();

  await reviewLink.click();
  await expect(page).toHaveURL(/\/review$/);

  // Scoped view: "Page reviews" heading, no kind-tab bar (Review.tsx
  // isAdmin={false} — only one implicit kind, nothing to switch between).
  await expect(page.getByRole("heading", { name: "Page reviews" })).toBeVisible();
  await expect(page.getByRole("tablist")).toHaveCount(0);

  // The seeded page_diff item renders with the real revision-diff artefact
  // (not a raw JSON dump) and a Publish action.
  const detail = page.locator("aside");
  await expect(detail.getByRole("button", { name: "Publish new revision" })).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByText("new line")).toBeVisible();

  const rowCountBefore = await page.getByRole("row").count();
  await detail.getByRole("button", { name: "Publish new revision" }).click();

  // Publish succeeds (was 403 before this task) — the item leaves the open
  // queue, either dropping the row count or (if it was the only row) showing
  // the empty-state placeholder.
  await expect(async () => {
    const rowCountAfter = await page.getByRole("row").count();
    const emptyVisible = await page
      .getByText(/No open items/)
      .isVisible()
      .catch(() => false);
    expect(rowCountAfter < rowCountBefore || emptyVisible).toBe(true);
  }).toPass({ timeout: 10_000 });

  // No error/forbidden state ever appeared (a 403 would render "Reviewer
  // access required" per Review.tsx's isAdmin=false forbidden copy).
  await expect(page.getByText(/Reviewer access required/)).toHaveCount(0);
  await expect(page.getByText(/Admin access required/)).toHaveCount(0);

  requests.assertLocalOnly();
});
