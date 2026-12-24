// Wave 6a Task A1c — shared DSN + fixture-credential constants for the
// disposable per-run fixture database. Used by playwright.config.ts (to
// point the uvicorn webServer at the clone), e2e/global-setup.ts (clone +
// login-user seed + seed-row assertions), and e2e/global-teardown.ts (drop).
// See .superpowers/sdd/A1c-report.md for the full design writeup.

export const TEMPLATE_DB_NAME = "km_e2e";

// Env var that PERSISTS the per-run disposable DB name across the config
// module load, globalSetup, and globalTeardown (Fix pass 2). See pwDbName().
const PW_DB_ENV = "KM_E2E_PW_DB";

/**
 * The disposable per-run fixture DB name, e.g. `km_e2e_pw_48213`.
 *
 * PER-RUN UNIQUE (Fix pass 2): a single shared `km_e2e_pw` constant meant two
 * concurrent `playwright test` runs would drop each other's DB mid-test. The
 * name is now suffixed with `process.pid`, so each `npx playwright test`
 * invocation (its own process) gets its own isolated clone.
 *
 * STABLE WITHIN A RUN: the chosen name is memoized into `process.env` on
 * first call and read back thereafter, so every consumer in the SAME runner
 * process agrees on ONE name. Playwright evaluates the config module (which
 * calls this via `pwDsn()` to build the uvicorn webServer's KM_DATABASE_URL),
 * then runs globalSetup, then globalTeardown — all in that one runner
 * process, so all three see the identical name. The env var is set before
 * the webServer and test-worker child processes are spawned, so they inherit
 * it too (workers don't actually need it — they reach the DB only via the
 * app over HTTP — but the inheritance keeps the value consistent everywhere).
 * The passing smoke test is itself the proof the names agree: if the uvicorn
 * DSN and the seeded DB disagreed, the real HTTP login would fail.
 */
export function pwDbName(): string {
  let name = process.env[PW_DB_ENV];
  if (!name) {
    name = `km_e2e_pw_${process.pid}`;
    process.env[PW_DB_ENV] = name;
  }
  return name;
}

/**
 * The e2e login credential. The pinned `km_e2e` fixture deliberately carries
 * NO km.users row (other integration suites depend on its exact state and
 * construct UserCtx in-process rather than logging in over HTTP), so
 * e2e/global-setup.ts SEEDS this user into the disposable per-run clone on
 * every run — via `km users create` (the production bcrypt path) — right
 * after cloning from km_e2e (coordinator decision 2026-07-13). The
 * credential therefore lives ONLY in the throwaway clone; it never touches
 * km_e2e or the production `km` database.
 *
 * A fixed, low-value test password is fine here: the clone is local-only,
 * dropped+recreated every run, and only ever holds synthetic eval-fixture
 * data (no real content leaves the host — NFR-1). Change DISPLAY and
 * PASSWORD together if either ever needs to move.
 */
export const E2E_LOGIN_DISPLAY = "e2e-admin";
export const E2E_LOGIN_PASSWORD = "E2e-Harness-Passw0rd!";

export interface Dsn {
  raw: string;
  withDb(dbName: string): string;
}

/**
 * Parse `KM_DATABASE_URL` and return a helper that swaps the database name
 * (e.g. `.../km` -> `.../km_e2e_pw`). Throws with an actionable message if
 * the env var is absent — the operator must source /etc/km/env first
 * (secrets live ONLY under /etc/km/env, never in the repo — CLAUDE.md).
 */
export function requireDsn(): Dsn {
  const raw = process.env.KM_DATABASE_URL;
  if (!raw) {
    throw new Error(
      "KM_DATABASE_URL is not set. Run `set -a; source /etc/km/env; set +a` " +
        "before `npx playwright test` — DB creds come from /etc/km/env only.",
    );
  }
  return {
    raw,
    withDb(dbName: string): string {
      const url = new URL(raw);
      url.pathname = `/${dbName}`;
      return url.toString();
    },
  };
}

/** DSN for the disposable per-run fixture DB (never the pinned km_e2e). */
export function pwDsn(): string {
  return requireDsn().withDb(pwDbName());
}
