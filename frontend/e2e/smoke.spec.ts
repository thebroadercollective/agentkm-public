// Wave 6a Task A1c — the ONE required smoke e2e (Bootstrap A1c / Test plan):
// log in -> /ask route renders -> nav is visible; zero external-host network
// requests (NFR-1). Also drives one stubbed /ask round-trip to prove the SSE
// stub is real, not decorative.
//
// Logs in as the E2E_LOGIN_DISPLAY user that global-setup.ts seeds into the
// disposable km_e2e_pw clone. If this file fails during global setup (before
// any assertion here runs), check the clone/seed steps in e2e/global-setup.ts
// and the writeup in .superpowers/sdd/A1c-report.md.
import { E2E_LOGIN_DISPLAY, E2E_LOGIN_PASSWORD } from "./db";
import { expect, stubAsk, test, trackRequests } from "./fixtures";

test("login -> /ask renders -> nav visible; hermetic (no external-host requests)", async ({
  page,
}) => {
  const requests = trackRequests(page);
  await stubAsk(page);

  await page.goto("/login");
  await page.getByLabel("Username").fill(E2E_LOGIN_DISPLAY);
  await page.getByLabel("Password").fill(E2E_LOGIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();

  // Login.tsx navigates to /ask on success.
  await expect(page).toHaveURL(/\/ask$/);

  // Nav visible (App.tsx topnav) + the /ask route actually rendered.
  await expect(page.getByRole("link", { name: "Ask" })).toBeVisible();
  await expect(page.getByText(E2E_LOGIN_DISPLAY, { exact: false })).toBeVisible();
  const queryBox = page.getByPlaceholder(/Ask the corpus/);
  await expect(queryBox).toBeVisible();

  // One stubbed round-trip: proves the /ask SSE interception is hermetic
  // (no LiteLLM/km-generate reachable — model endpoints are down this wave).
  await queryBox.fill("what is the seal material?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText("Stubbed answer text.")).toBeVisible();

  requests.assertLocalOnly();
});
