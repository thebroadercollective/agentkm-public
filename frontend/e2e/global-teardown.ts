// Wave 6a Task A1c (Fix pass 2) — Playwright globalTeardown: drops this run's
// disposable clone so per-run `km_e2e_pw_<pid>` databases don't accumulate.
//
// Runs in the same runner process as the config load + globalSetup, so
// pwDbName() returns the SAME name that was created this run (memoized in
// process.env — see db.ts). Best-effort: a failure here must NOT fail an
// otherwise-green run — the next run's `DROP DATABASE IF EXISTS` (in
// global-setup, for its own name) plus this teardown are belt-and-braces. A
// leaked clone is harmless (it's an isolated per-pid DB) and would be cleaned
// by the next teardown that reuses that pid, so we log and move on.
//
// km_e2e is never touched here — only the disposable clone is dropped.
import { pwDbName } from "./db";
import { terminateAndDropDb } from "./pgadmin";

export default async function globalTeardown(): Promise<void> {
  const pwName = pwDbName();
  try {
    await terminateAndDropDb(pwName);
    console.log(`[e2e/global-teardown] dropped disposable DB ${pwName}.`);
  } catch (e) {
    console.warn(
      `[e2e/global-teardown] could not drop ${pwName} (harmless — it is an isolated per-run DB; ` +
        `leaving it for a later cleanup): ${String(e)}`,
    );
  }
}
