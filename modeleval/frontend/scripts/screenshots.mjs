// Screenshot walkthrough of every view on mock data, light + dark, 1440 px and 390 px.
// Usage: npx vite preview --port 5190 &  then  node scripts/screenshots.mjs [baseUrl] [outDir]
// Mock data holds no corpus text, so the images may be committed.
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";

import { chromium } from "@playwright/test";

const base = process.argv[2] ?? "http://127.0.0.1:5190";
const out = resolve(process.argv[3] ?? "../../eval/reports/session-139/model-eval/ui");
mkdirSync(out, { recursive: true });

const VIEWS = [
  { name: "runs", path: "/" },
  { name: "new-evaluation", path: "/new", act: "preflight" },
  { name: "run-live", path: "/runs/r-7k2m/live", wait: 2500 },
  { name: "results", path: "/runs/r-nv4q?suite=adjudication" },
  { name: "results-generate", path: "/runs/r-nv4q?suite=generate" },
  { name: "results-judge-unreliable", path: "/runs/r-old1" },
  { name: "results-item", path: "/runs/r-base1?suite=generate", act: "item" },
  { name: "compare", path: "/compare?runs=r-base1,r-nv4q,r-g27b&ref=r-base1" },
  { name: "compare-detail", path: "/compare?runs=r-base1,r-nv4q,r-g27b&ref=r-base1&suite=generate", act: "scroll-detail" },
  { name: "compare-refused", path: "/compare?runs=r-base1,r-old1&ref=r-base1" },
  { name: "packs", path: "/packs" },
  { name: "save-modal", path: "/", act: "save" },
];

const browser = await chromium.launch();
for (const theme of ["light", "dark"]) {
  for (const width of [1440, 390]) {
    const ctx = await browser.newContext({ viewport: { width, height: width > 600 ? 900 : 844 }, deviceScaleFactor: 1, colorScheme: theme });
    await ctx.addInitScript((t) => {
      try {
        localStorage.setItem("kmeval-theme", t);
      } catch {
        /* ignore */
      }
    }, theme);
    const page = await ctx.newPage();
    for (const v of VIEWS) {
      const sep = v.path.includes("?") ? "&" : "?";
      await page.goto(`${base}${v.path}${sep}mock=1`, { waitUntil: "networkidle" });
      await page.waitForTimeout(v.wait ?? 600);
      let fullPage = true;
      if (v.act === "preflight") {
        await page.getByLabel("Endpoint URL").fill("http://192.0.2.21:8000/v1");
        await page.getByLabel("Model at that URL").fill("qwen3.8-35b-a3b-nvfp4-think");
        await page.getByLabel("API key").fill("sk-mock");
        await page.getByLabel("Display name").fill("Qwen3.8 35B-A3B");
        await page.getByLabel("Quantisation").fill("NVFP4");
        for (const t of await page.locator(".suite-option input").all()) await t.check();
        await page.getByRole("button", { name: /Run preflight/ }).click();
        await page.waitForSelector(".checklist");
      }
      if (v.act === "item") {
        await page.locator(".explorer tbody tr").first().click();
        await page.waitForSelector(".item-detail");
        await page.locator(".call summary").first().click();
        fullPage = false;
      }
      if (v.act === "scroll-detail") {
        await page.locator(".tabpanel").scrollIntoViewIfNeeded();
      }
      if (v.act === "save") {
        await page.getByRole("button", { name: "Save run" }).first().click();
        await page.getByRole("textbox", { name: "Description" }).fill(Array.from({ length: 120 }, (_, i) => `word${i + 1}`).join(" "));
        fullPage = false;
      }
      // Let dialog / drawer entry animations settle before capturing.
      if (!fullPage) await page.waitForTimeout(400);
      if (fullPage) await page.evaluate(() => window.scrollTo(0, 0));
      const file = `${out}/${v.name}-${theme}-${width}.png`;
      await page.screenshot({ path: file, fullPage });
      console.log(file);
    }
    await ctx.close();
  }
}
await browser.close();
