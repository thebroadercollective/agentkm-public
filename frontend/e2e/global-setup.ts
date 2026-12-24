// Wave 6a Task A1c — Playwright globalSetup: resets the DISPOSABLE per-run
// fixture database (`km_e2e_pw_<pid>`, see db.ts pwDbName) from the pinned
// `km_e2e` template (never mutates km_e2e itself — integration/live-eval
// suites assert its exact row counts), SEEDS the e2e login user INTO the
// throwaway clone, then asserts the e2e-required seed rows exist in it.
//
// Ordering note: Playwright starts `webServer` entries BEFORE running
// globalSetup (confirmed against the Playwright source: web-server.spec.ts /
// tasks.ts task ordering). That is safe here because (a) `GET /healthz`
// (uvicorn's readiness probe — see playwright.config.ts) does NOT touch the
// database (src/km/api/app.py: "No DB touch — liveness, not readiness"), and
// (b) `km.api.app`'s SQLAlchemy engine is created lazily on first request
// (`_engine_for`), never at import/startup — so uvicorn can bind to :8000
// and report "ready" before the clone exists; by the time any TEST issues a
// real DB-touching request (login), this globalSetup has already completed.
//
// LOGIN-USER SEEDING (coordinator decision 2026-07-13): the pinned `km_e2e`
// fixture deliberately carries NO km.users row (other integration suites
// depend on its exact state and construct UserCtx in-process rather than
// logging in over HTTP). Rather than write a login credential into that
// shared fixture, this harness seeds a KNOWN e2e login user into the
// DISPOSABLE clone on every run, via the project's own `km users create` CLI
// (the production bcrypt path in src/km/cli/users.py — no hand-rolled hash).
// km_e2e stays pristine (re-verify users=0 before AND after — see
// .superpowers/sdd/A1c-report.md). The credential lives ONLY in the throwaway
// clone; it never reaches km_e2e or the production `km` DB.
//
// FAIL-LOUD POLICY (Task A1c contract): the seed-row assertions still fail
// loud if a required NON-login row (entity-with-page, open tension,
// page_diff item) is missing from the km_e2e template — that would be a real
// fixture regression this harness must not paper over. Only the login user
// is provisioned by this script (it is intentionally absent from km_e2e);
// everything else must already exist upstream.
//
// The privileged DDL helpers (sudo-postgres psql, contention retry, terminate
// + drop) live in e2e/pgadmin.ts — see its header for the privilege note.
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  E2E_LOGIN_DISPLAY,
  E2E_LOGIN_PASSWORD,
  TEMPLATE_DB_NAME,
  pwDbName,
  requireDsn,
} from "./db";
import { sudoPsqlExec, terminateAndDropDb, withContentionRetry } from "./pgadmin";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "..", "..");
const KM_CLI = path.join(REPO_ROOT, ".venv", "bin", "km");

/** `-tA`: tuples-only, unaligned — returns the first column of the first row
 * as a trimmed string, or "" if the query returned no rows. Runs as the
 * ordinary `km` role against the given DSN — no elevated privilege needed for
 * SELECTs. `vars` become `-v key=value` binds (`:'key'` in the SQL); the SQL
 * is fed via STDIN, not `-c`, because `:'var'` interpolation only runs when
 * psql reads from a file/stdin (see pgadmin.ts sudoPsqlExec for the details). */
function psqlQuery(dsn: string, sql: string, vars: Record<string, string> = {}): string {
  const varArgs = Object.entries(vars).flatMap(([k, v]) => ["-v", `${k}=${v}`]);
  return execFileSync("psql", [dsn, "-v", "ON_ERROR_STOP=1", ...varArgs, "-tA"], {
    input: sql,
    encoding: "utf-8",
    stdio: ["pipe", "pipe", "pipe"],
  }).trim();
}

/**
 * Seed the known e2e login user INTO the freshly-cloned disposable DB (never
 * km_e2e — see the file header). Uses the project's own `km users create`
 * CLI so the password is hashed through the exact production bcrypt path
 * (src/km/api/auth.py hash_password, invoked by src/km/cli/users.py), not a
 * hand-rolled INSERT. The clone starts from km_e2e's zero-users state every
 * run, so this create never collides with a pre-existing row (idempotent by
 * construction: drop+clone wipes it, then this re-adds exactly one).
 *
 * The password is fed via `--password-stdin` (never on argv — it would leak
 * into the process table / audit log). KM_DATABASE_URL is overridden to the
 * clone's DSN for THIS child process only.
 */
function seedLoginUser(pwDbDsn: string): void {
  execFileSync(
    KM_CLI,
    [
      "users",
      "create",
      E2E_LOGIN_DISPLAY,
      "--role",
      "admin",
      "--can-adjudicate",
      "--password-stdin",
    ],
    {
      input: `${E2E_LOGIN_PASSWORD}\n`,
      env: { ...process.env, KM_DATABASE_URL: pwDbDsn },
      stdio: ["pipe", "pipe", "pipe"],
    },
  );
}

async function resetDisposableDb(pwName: string): Promise<void> {
  // Terminate any lingering backends on the clone from a previous run and
  // DROP it (contention-retried in pgadmin — never touches km_e2e's
  // connections).
  await terminateAndDropDb(pwName);

  // OWNER km: the clone must be fully readable/writable by the ordinary `km`
  // role (uvicorn and the seed-row assertions both connect as km, never as
  // postgres) — a bare CREATE DATABASE run as the postgres superuser would
  // otherwise leave the clone owned by postgres. `:"db"` / `:"tmpl"` are
  // quoted-identifier binds; `km` is a fixed, non-dynamic role name.
  await withContentionRetry(`CREATE DATABASE ${pwName} TEMPLATE ${TEMPLATE_DB_NAME}`, () =>
    sudoPsqlExec('CREATE DATABASE :"db" TEMPLATE :"tmpl" OWNER km;', {
      db: pwName,
      tmpl: TEMPLATE_DB_NAME,
    }),
  );
}

function assertSeedRows(pwDsn: string, pwName: string): void {
  const gaps: string[] = [];

  // Post-seed sanity check: seedLoginUser() ran just before this and should
  // have created the e2e-admin row in the clone. Its ABSENCE here means the
  // seeding step silently failed (not a km_e2e fixture gap) — surface that
  // distinctly.
  const userRow = psqlQuery(
    pwDsn,
    "SELECT user_id FROM km.users WHERE lower(display) = lower(:'disp');",
    { disp: E2E_LOGIN_DISPLAY },
  );
  if (!userRow) {
    const totalUsers = psqlQuery(pwDsn, "SELECT count(*) FROM km.users;");
    gaps.push(
      `login user: seedLoginUser() did NOT produce a km.users row for ` +
        `display='${E2E_LOGIN_DISPLAY}' in ${pwName} (km.users count=${totalUsers}). ` +
        `This is a SEEDING failure in the harness, not a ${TEMPLATE_DB_NAME} fixture gap — ` +
        `check the '${KM_CLI} users create' invocation above.`,
    );
  }

  const entityPage = psqlQuery(
    pwDsn,
    "SELECT e.entity_id FROM km.entities e JOIN km.pages p ON p.entity_id = e.entity_id LIMIT 1;",
  );
  if (!entityPage) {
    gaps.push("planted entity-with-page: no km.entities row joins to a km.pages row.");
  }

  const openTension = psqlQuery(
    pwDsn,
    "SELECT tension_id FROM km.tensions WHERE status = 'open' LIMIT 1;",
  );
  if (!openTension) {
    gaps.push("open tension: km.tensions has no status='open' row.");
  }

  const pageDiffItem = psqlQuery(
    pwDsn,
    "SELECT item_id FROM km.review_items WHERE kind = 'page_diff' AND status = 'open' LIMIT 1;",
  );
  if (!pageDiffItem) {
    gaps.push("page_diff review item: km.review_items has no kind='page_diff' status='open' row.");
  }

  if (gaps.length > 0) {
    throw new Error(
      `[e2e/global-setup] ${TEMPLATE_DB_NAME} fixture is missing required seed row(s) — FAILING LOUD ` +
        `per Wave 6a Task A1c's contract ("confirm what it contains and document any gap in your ` +
        `report rather than silently passing"; "if the required seed rows don't exist ... return ` +
        `BLOCKED ... don't fake it"). This harness never fabricates fixture data into ${pwName} ` +
        `to paper over a gap in the pinned ${TEMPLATE_DB_NAME}. Full writeup: ` +
        `.superpowers/sdd/A1c-report.md.\n\n` +
        gaps.map((g) => `  - ${g}`).join("\n") +
        "\n",
    );
  }

  console.log(`[e2e/global-setup] all required seed rows present in ${pwName}.`);
}

export default async function globalSetup(): Promise<void> {
  const dsn = requireDsn(); // validates KM_DATABASE_URL is set; also used below for the km-role DSN
  const pwName = pwDbName(); // per-run unique (km_e2e_pw_<pid>), memoized in process.env — see db.ts
  const pwDbDsn = dsn.withDb(pwName);

  console.log(
    `[e2e/global-setup] resetting disposable DB ${pwName} from template ${TEMPLATE_DB_NAME}…`,
  );
  await resetDisposableDb(pwName);
  console.log(`[e2e/global-setup] ${pwName} created.`);

  console.log(`[e2e/global-setup] seeding e2e login user '${E2E_LOGIN_DISPLAY}' into ${pwName}…`);
  seedLoginUser(pwDbDsn);

  assertSeedRows(pwDbDsn, pwName);
}
