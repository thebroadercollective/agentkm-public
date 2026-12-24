// Session 141 lane E2E (IMPLEMENTATION-PLAN §4 P2b, UIWIRE row 4) — the conversational-Ask scenario end to end in a
// real browser against a LIVE dev stack (playwright.conversation.config.ts says how to run it):
//   log in -> a first question -> a drill-down naming [n] (reading chip, "Searching for:", "Following up on [n]",
//   global numbers in the sources rail) -> a reshape "as a short table" ("no new search", cites only what it carried)
//   -> Consolidate (off after one answer, on after two; its turn re-uses the numbers, no new source) -> reload and
//   resume from the URL, then from the rail's Conversations list -> rename + star from the rail / header ->
//   Export -> Markdown (a download; OI-805: the Export menu).
// Every assertion is on STRUCTURE and UI state (turn sections, chips, numbers, buttons, the export's shape) and
// never on model wording. The live model decides the kind of a follow-up; the drill-down's focus is the
// deterministic named-[n] pre-pass, so "Following up on [n]" holds whatever kind the model picks, and the kinds seen
// are written to the run record rather than asserted (except the reshape chip, the feature under test).
// Skipped unless KM_E2E_LIVE=1 AND the run uses playwright.conversation.config.ts (it sets
// KM_E2E_CONV_HARNESS=1), so a KM_E2E_LIVE leaking into `npm run e2e` (the offline stub harness, which also collects
// this file) still skips it. The NFR-1 locality check and the run record hold on every exit path (afterEach). Corpus text never leaves the browser
// except into KM_E2E_CONV_SHOTS (screenshots + the export, a local-only directory); the run record is counts only.
import fs from "node:fs";
import path from "node:path";

import type { Locator, Page } from "@playwright/test";

import { expect, test, trackRequests } from "./fixtures";

const LIVE = process.env.KM_E2E_LIVE === "1";
/** Set by playwright.conversation.config.ts only; the offline harness (playwright.config.ts) never sets it. */
const CONV_HARNESS = process.env.KM_E2E_CONV_HARNESS === "1";
const USER = process.env.KM_E2E_CONV_USER ?? "";
const PASSWORD = process.env.KM_E2E_CONV_PASSWORD ?? "";
const QUESTION = process.env.KM_E2E_CONV_QUESTION ?? "";
const RECORD = process.env.KM_E2E_CONV_RECORD ?? "";
const SHOTS = process.env.KM_E2E_CONV_SHOTS ?? "";
/** One live turn's ceiling (a shared engine; the rehearsal's slowest turn took 101 s). */
const TURN_MS = Number(process.env.KM_E2E_CONV_TURN_MS ?? 300_000);

/** UI strings the spec keys on (frontend/src/views/ask/conversationModel.ts, ConversationAsk.tsx). */
const RESHAPE_TEXT = "Reworking the previous answer — no new search";
/** The follow-ups the spec sends (fixed, so the export's turn headings are known). */
const DRILL = (n: number) => `Tell me more about [${n}]`;
const RESHAPE_ASK = "Show that as a short table";
const KIND_LABELS = ["Question", "Drill-down", "New aspect", "Reshape", "Consolidated answer"];

const record: Record<string, unknown> = {
  spec: "e2e/conversation.spec.ts",
  steps: [] as string[],
  ok: false,
};
const step = (s: string) => (record.steps as string[]).push(s);

const turnSection = (page: Page, i: number): Locator => page.locator(`section[data-turn="${i}"]`);
const pageHeader = (page: Page): Locator => page.locator("header", { has: page.locator("h1") });
const sourcesRail = (page: Page): Locator => page.locator('aside[aria-label="Sources"]');
const convList = (page: Page): Locator => page.getByRole("list", { name: "Conversations" });

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
}

/** The global numbers a turn's DISPLAYED answer marks (AnswerView's data-cite marks). */
async function marks(page: Page, i: number): Promise<number[]> {
  const vals = await turnSection(page, i)
    .locator('article[aria-label="Answer"] [data-cite]')
    .evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-cite"))));
  return [...new Set(vals)].filter((n) => Number.isInteger(n) && n > 0).sort((a, b) => a - b);
}

/** The rail's RENDERED source numbers (li#source-<n>) and its header count. The rendered entries are the cited
 * groups only: the "In context, not cited" group is collapsed by default (ConversationSources.tsx, DESIGN §4.2), so
 * `numbers.length` (the record's rail_rendered) is below `count` (rail_count) whenever a turn had uncited context. */
async function railNumbers(page: Page): Promise<{ numbers: number[]; count: number }> {
  const rail = sourcesRail(page);
  const numbers = await rail
    .locator('li[id^="source-"]')
    .evaluateAll((els) => els.map((e) => Number(e.id.slice("source-".length))));
  const head = await rail.getByRole("heading", { level: 2 }).first().innerText();
  return { numbers, count: Number(/(\d+)\s*$/.exec(head.trim())?.[1] ?? NaN) };
}

/** Send one composer turn and wait until it lands as turn `i` (an Answer article in section[data-turn=i]). */
async function ask(page: Page, i: number, text: string): Promise<void> {
  const box = page.getByLabel("Ask the corpus", { exact: true });
  await box.fill(text);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await waitTurn(page, i);
}

async function waitTurn(page: Page, i: number): Promise<void> {
  const failed = page.getByRole("region", { name: "Turn that failed" });
  const answer = turnSection(page, i).locator('article[aria-label="Answer"]');
  await expect(answer.or(failed).first()).toBeVisible({ timeout: TURN_MS });
  await expect(failed, "a live turn failed (error frame)").toHaveCount(0);
  await expect(page.getByRole("region", { name: "Turn in progress" })).toHaveCount(0);
}

async function kindOf(page: Page, i: number): Promise<string | null> {
  const chip = turnSection(page, i).getByRole("note", { name: "How this follow-up was read" });
  if ((await chip.count()) === 0) return null;
  const line = await chip.locator("p").first().innerText();
  return KIND_LABELS.find((k) => line.startsWith(k)) ?? line.split(/\s/)[0];
}

test.describe("conversational Ask, live (lane E2E)", () => {
  test.skip(
    !LIVE || !CONV_HARNESS,
    "live-model e2e: set KM_E2E_LIVE=1 and run playwright.conversation.config.ts",
  );

  let requests: { assertLocalOnly(): void } | null = null;
  test.beforeEach(({ page }) => {
    requests = trackRequests(page);
  });
  // On EVERY exit path (pass, an assertion failure, a timeout): the NFR-1 check runs and the record says how far the
  // run got (failed_after = the last step that completed, "none" before login).
  // eslint-disable-next-line no-empty-pattern -- Playwright requires a destructured fixtures argument
  test.afterEach(({}, testInfo) => {
    const steps = record.steps as string[];
    record.status = testInfo.status;
    if (testInfo.status !== testInfo.expectedStatus) {
      record.ok = false;
      record.failed_after = steps.at(-1) ?? "none";
    }
    try {
      requests?.assertLocalOnly();
      record.local_only = true;
    } catch (e) {
      // E2E-R2-1: a locality failure fails the RUN even when the body passed.
      record.local_only = false;
      record.ok = false;
      record.status = "failed";
      record.failed_after = record.failed_after ?? "locality";
      throw e;
    }
  });

  test.afterAll(() => {
    if (RECORD) fs.writeFileSync(RECORD, `${JSON.stringify(record, null, 1)}\n`);
  });

  test("ask, drill down, reshape, consolidate, resume, rename, star, export", async ({ page }) => {
    expect(
      USER && PASSWORD && QUESTION,
      "KM_E2E_CONV_USER/PASSWORD/QUESTION must be set",
    ).toBeTruthy();
    if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });

    // ---- log in (a throwaway user on the clone)
    await page.goto("/login");
    await page.getByLabel("Username").fill(USER);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/ask$/);
    // The lever is on: the conversation page (hero + the rail's Conversations section), not the single-turn page.
    await expect(page.getByRole("heading", { name: "Ask the corpus" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Conversations/ })).toBeVisible();
    step("login");

    // ---- turn 1: a first question
    await ask(page, 0, QUESTION);
    await expect(page).toHaveURL(/\/ask\/c\/[0-9a-f-]{36}(#t0)?$/);
    const conversationId = /\/ask\/c\/([0-9a-f-]{36})/.exec(page.url())![1];
    const m0 = await marks(page, 0);
    expect(m0.length, "the first answer cites at least one source").toBeGreaterThan(0);
    expect(await kindOf(page, 0), "a first turn has no reading chip").toBeNull();
    const rail1 = await railNumbers(page);
    // Global numbers: no number is rendered twice; the header count is the conversation's source count (the
    // collapsed uncited group is counted there but not rendered, see railNumbers).
    expect(new Set(rail1.numbers).size).toBe(rail1.numbers.length);
    for (const n of m0) expect(rail1.numbers, `cited [${n}] is in the rail`).toContain(n);
    // Consolidate needs two answered turns.
    await expect(
      pageHeader(page).getByRole("button", { name: "Consolidate", exact: true }),
    ).toBeDisabled();
    await expect(page.getByText("Available once two questions have answers.")).toBeVisible();
    const n = m0[0];
    const titleOfN = await sourcesRail(page)
      .locator(`li#source-${n} [data-rail-entry]`)
      .textContent();
    record.turn1 = {
      cited: m0.length,
      rail_count: rail1.count,
      rail_rendered: rail1.numbers.length,
    };
    await shot(page, "01-first-answer");
    step("turn1");

    // ---- turn 2: a drill-down naming [n]
    await ask(page, 1, DRILL(n));
    const chip = turnSection(page, 1).getByRole("note", { name: "How this follow-up was read" });
    await expect(chip).toBeVisible();
    await expect(chip).toContainText("Searching for:");
    await expect(chip).toContainText("Following up on");
    // The named number in the chip is a live mark of the SAME global source (DESIGN §4.2).
    await expect(chip.locator(`[data-cite-ref="${n}"]`)).toBeVisible();
    const kind2 = await kindOf(page, 1);
    const m1 = await marks(page, 1);
    expect(m1.length, "the drill-down answer cites at least one source").toBeGreaterThan(0);
    const rail2 = await railNumbers(page);
    expect(new Set(rail2.numbers).size).toBe(rail2.numbers.length);
    expect(rail2.count, "numbers are only ever added").toBeGreaterThanOrEqual(rail1.count);
    for (const k of m1) expect(rail2.numbers, `cited [${k}] is in the rail`).toContain(k);
    // [n] still names the same source: global numbering is stable across turns.
    expect(await sourcesRail(page).locator(`li#source-${n} [data-rail-entry]`).textContent()).toBe(
      titleOfN,
    );
    // The rail groups by the selected (= newest) turn.
    await expect(
      sourcesRail(page).getByRole("heading", { name: /Cited in this turn/ }),
    ).toBeVisible();
    if (m0.some((k) => !m1.includes(k)))
      await expect(sourcesRail(page).getByRole("heading", { name: /Cited earlier/ })).toBeVisible();
    // Selecting turn 1 regroups the rail around it.
    await turnSection(page, 0)
      .locator("h2")
      .first()
      .click({ position: { x: 2, y: 2 } });
    await expect(turnSection(page, 0)).toHaveAttribute("data-selected", "");
    await expect(
      sourcesRail(page)
        .getByRole("region", { name: /Cited in this turn/ })
        .locator('li[id^="source-"]'),
    ).toHaveCount(m0.length);
    await expect(
      pageHeader(page).getByRole("button", { name: "Consolidate", exact: true }),
    ).toBeEnabled();
    record.turn2 = {
      kind: kind2,
      cited: m1.length,
      rail_count: rail2.count,
      new_numbers: rail2.count - rail1.count,
      named_number_cited_again: m1.includes(n),
    };
    await shot(page, "02-drilldown");
    step("turn2");

    // ---- turn 3: a reshape — no new search, cites only the reworked answer's sources
    await ask(page, 2, RESHAPE_ASK);
    const chip3 = turnSection(page, 2).getByRole("note", { name: "How this follow-up was read" });
    await expect(chip3).toContainText(RESHAPE_TEXT);
    await expect(chip3).not.toContainText("Searching for:");
    const m2 = await marks(page, 2);
    for (const k of m2) expect(m1, `the reshape cites [${k}] only if turn 2 did`).toContain(k);
    const rail3 = await railNumbers(page);
    expect(rail3.count, "a reshape adds no source").toBe(rail2.count);
    record.turn3 = {
      kind: await kindOf(page, 2),
      cited: m2.length,
      has_table: (await turnSection(page, 2).locator("article table").count()) > 0,
      rail_count: rail3.count,
    };
    await shot(page, "03-reshape");
    step("turn3");

    // ---- turn 4: Consolidate — a consolidated turn re-using the numbers, no new search
    await pageHeader(page).getByRole("button", { name: "Consolidate", exact: true }).click();
    await waitTurn(page, 3);
    await expect(turnSection(page, 3).locator("h2").first()).toHaveText("Consolidated answer");
    const m3 = await marks(page, 3);
    const earlier = new Set([...m0, ...m1, ...m2]);
    expect(m3.length, "the consolidated answer cites sources").toBeGreaterThan(0);
    for (const k of m3)
      expect(earlier.has(k), `consolidation cites [${k}] from an earlier turn`).toBe(true);
    const rail4 = await railNumbers(page);
    expect(rail4.count, "a consolidation adds no source").toBe(rail3.count);
    // Every turn has its own per-turn export (OI-805); the consolidated one included.
    await expect(turnSection(page, 3).getByRole("button", { name: "Export turn 4" })).toBeVisible();
    record.turn4 = {
      cited: m3.length,
      rail_count: rail4.count,
      sections_h: await turnSection(page, 3).locator("article h2, article h3").count(),
    };
    await shot(page, "04-consolidated");
    step("turn4");

    // ---- reload: the conversation re-renders from stored rows (never re-run)
    await page.reload();
    for (let i = 0; i < 4; i++)
      await expect(turnSection(page, i).locator('article[aria-label="Answer"]')).toBeVisible();
    await expect(turnSection(page, 4)).toHaveCount(0);
    expect(await marks(page, 1)).toEqual(m1);
    expect((await railNumbers(page)).count).toBe(rail4.count);
    await expect(
      turnSection(page, 1).getByRole("note", { name: "How this follow-up was read" }),
    ).toContainText("Following up on");
    step("reload");

    // ---- resume from the rail: leave for a new conversation, then open it from the Conversations list
    await pageHeader(page).getByRole("button", { name: "New conversation" }).click();
    await expect(page).toHaveURL(/\/ask$/);
    await expect(page.getByRole("heading", { name: "Ask the corpus" })).toBeVisible();
    const row = convList(page).locator(`a[href="/ask/c/${conversationId}"]`);
    await expect(row).toHaveCount(1);
    const oldTitle = (await row.innerText()).trim();
    await row.click();
    await expect(page).toHaveURL(new RegExp(`/ask/c/${conversationId}`));
    for (let i = 0; i < 4; i++)
      await expect(turnSection(page, i).locator('article[aria-label="Answer"]')).toBeVisible();
    await expect(pageHeader(page).locator("h1")).toHaveText(oldTitle);
    step("resume-from-rail");

    // ---- rename from the rail; the open conversation's header follows
    const newTitle = `e2e renamed ${Date.now()}`;
    // Titles repeat across conversations: scope every row action to THIS conversation's row.
    const rowLi = convList(page).locator("li", {
      has: page.locator(`a[href="/ask/c/${conversationId}"]`),
    });
    await rowLi.getByRole("button", { name: `Rename ${oldTitle}`, exact: true }).click();
    // While editing, the row is a form (its link is gone): the only title input in the list.
    const input = convList(page).getByLabel("Conversation title");
    await input.fill(newTitle);
    await convList(page).getByRole("button", { name: "Save title" }).click();
    await expect(convList(page).locator(`a[href="/ask/c/${conversationId}"]`)).toHaveText(newTitle);
    await expect(pageHeader(page).locator("h1")).toHaveText(newTitle);
    step("rename");

    // ---- star from the header; the rail row follows
    const star = pageHeader(page).getByRole("button", { name: "Star", exact: true });
    await expect(star).toHaveAttribute("aria-pressed", "false");
    await star.click();
    await expect(
      pageHeader(page).getByRole("button", { name: "Starred", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      rowLi.getByRole("button", { name: `Unstar ${newTitle}`, exact: true }),
    ).toBeVisible();
    // The rail's "Starred" filter lists it.
    await page
      .getByRole("radiogroup", { name: "Show conversations" })
      .getByRole("radio", { name: "Starred" })
      .click();
    await expect(convList(page).locator(`a[href="/ask/c/${conversationId}"]`)).toHaveCount(1);
    await page
      .getByRole("radiogroup", { name: "Show conversations" })
      .getByRole("radio", { name: "All" })
      .click();
    step("star");

    // ---- export Markdown (a download): its shape, never its wording
    await pageHeader(page).getByRole("button", { name: "Export conversation" }).click();
    const [download] = await Promise.all([
      page.waitForEvent("download", { timeout: 60_000 }),
      pageHeader(page).getByRole("menuitem", { name: "Markdown" }).click(),
    ]);
    expect(download.suggestedFilename()).toMatch(/\.md$/);
    const file = SHOTS ? path.join(SHOTS, "export.md") : await download.path();
    if (SHOTS) await download.saveAs(file);
    const md = fs.readFileSync(file, "utf-8");
    const lines = md.split("\n");
    expect(lines[0]).toBe(`# ${newTitle}`);
    const heads = lines.filter((l) => l.startsWith("## "));
    expect(heads.at(-1)).toBe("## Sources");
    // Each turn's heading, in turn order (API-CONTRACT §3: "## <user text>", "## Consolidate" for a consolidation).
    // An answer may carry "## " headings of its own, so turn headings are found by text, not counted.
    const turnHeads = [QUESTION, DRILL(n), RESHAPE_ASK, "Consolidate"].map((t) =>
      lines.indexOf(`## ${t}`),
    );
    for (const at of turnHeads) expect(at, "every turn has its heading").toBeGreaterThan(0);
    expect(
      [...turnHeads].sort((a, b) => a - b),
      "turn headings in turn order",
    ).toEqual(turnHeads);
    expect(lines.indexOf("## Sources")).toBeGreaterThan(turnHeads[3]);
    const listed = lines
      .filter((l) => /^- \[\d+\] /.test(l))
      .map((l) => Number(/^- \[(\d+)\]/.exec(l)![1]));
    const allMarks = new Set([...m0, ...m1, ...m2, ...m3]);
    for (const k of allMarks) expect(listed, `export lists cited [${k}]`).toContain(k);
    await expect(page.getByText(/^Exported .+\.md\.$/)).toBeVisible();
    record.export = {
      filename_md: true,
      turn_headings_found: turnHeads.filter((at) => at > 0).length,
      other_h2_headings: heads.length - 1 - turnHeads.length,
      sources_listed: listed.length,
    };
    step("export");

    record.rail_final = rail4.count;
    record.ok = true;
  });
});
