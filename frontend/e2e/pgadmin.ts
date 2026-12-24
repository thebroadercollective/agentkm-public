// Wave 6a Task A1c (Fix pass 2) — privileged Postgres helpers shared by
// e2e/global-setup.ts (clone) and e2e/global-teardown.ts (drop).
//
// Privilege note: the `km` role (the only credential this harness reads —
// from /etc/km/env) deliberately has NO CREATEDB (confirmed: `SELECT
// rolcreatedb FROM pg_roles WHERE rolname='km'` -> false). DROP/CREATE
// DATABASE therefore run via `sudo -u postgres psql` (local peer auth, no
// DSN/password needed) — the same "run as a postgres superuser" convention
// deploy/create-db.sh already documents, and this host grants the `ai` OS
// user passwordless sudo for exactly this. Only database-level DDL runs
// elevated; the seed-row assertions in global-setup connect as the ordinary
// `km` role. Widening `km` with CREATEDB was considered and rejected — that
// would grant `km` (the role the production API and every worker also
// authenticate as) blanket create/drop-any-database power just to satisfy a
// local test harness; scoping the elevation to `sudo -u postgres` is the
// least-privilege choice.
//
// SQL hardening: identifiers/literals are passed as `psql -v` bind variables
// (`:"var"` = quoted identifier, `:'var'` = quoted string literal) rather
// than string-interpolated into the SQL text.
import { execFileSync } from "node:child_process";

export const DB_MAX_ATTEMPTS = 5;
export const DB_RETRY_DELAY_MS = 2000;

// Postgres' error text when a DROP/CREATE cannot proceed because the target
// (or, for CREATE ... TEMPLATE, the source) still has live connections.
export const DB_CONTENTION = "is being accessed by other users";

/** What `execFileSync` throws: an Error carrying the child's captured stderr. */
interface ExecError extends Error {
  stderr?: Buffer | string;
}

/**
 * OI-38: narrowed with a real guard instead of a blind `e as ExecError` cast.
 * The old cast made `err.message` type-safe-looking on a value that may be a
 * string, a number, or null — every caller path here feeds the result into a
 * `.includes(DB_CONTENTION)` contention test, so a thrown non-Error silently
 * became `undefined.includes(...)` at runtime rather than a type error.
 */
function isExecError(e: unknown): e is ExecError {
  return e instanceof Error;
}

export function stderrOf(e: unknown): string {
  if (!isExecError(e)) return String(e);
  const raw = e.stderr;
  if (raw) return (typeof raw === "string" ? raw : raw.toString("utf-8")).trim();
  return e.message || String(e);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Run one SQL statement as the `postgres` superuser (see the privilege
 * note). `vars` become `-v key=value` psql bind variables; reference them in
 * `sql` as `:"key"` (quoted identifier) or `:'key'` (quoted string literal).
 *
 * The SQL is fed via STDIN, not `-c`: psql's `:'var'`/`:"var"` interpolation
 * is a client-side feature that only runs when reading from a file/stdin —
 * `-c` sends the string straight to the server, which does not understand the
 * `:var` syntax (verified: `-c` with `:'db'` -> "syntax error at or near :"). */
export function sudoPsqlExec(sql: string, vars: Record<string, string> = {}): void {
  const varArgs = Object.entries(vars).flatMap(([k, v]) => ["-v", `${k}=${v}`]);
  execFileSync("sudo", ["-n", "-u", "postgres", "psql", "-v", "ON_ERROR_STOP=1", ...varArgs], {
    input: sql,
    stdio: ["pipe", "pipe", "pipe"],
  });
}

/**
 * Run `fn` (a DDL statement), retrying ONLY on the transient
 * "is being accessed by other users" contention — plausible when other Wave
 * 6a agents/suites run integration tests against `km_e2e` (the CREATE
 * TEMPLATE source) or when a just-terminated connection to the target
 * lingers. Any other error (permissions, missing template, ...) fails fast
 * and loud rather than burning the whole retry budget on something that will
 * never self-resolve.
 */
export async function withContentionRetry(label: string, fn: () => void): Promise<void> {
  let lastErr: unknown;
  for (let attempt = 1; attempt <= DB_MAX_ATTEMPTS; attempt++) {
    try {
      fn();
      return;
    } catch (e) {
      const stderr = stderrOf(e);
      if (!stderr.includes(DB_CONTENTION)) {
        throw new Error(`[e2e] ${label} failed: ${stderr}`);
      }
      lastErr = stderr;
      console.warn(
        `[e2e] ${label} attempt ${attempt}/${DB_MAX_ATTEMPTS} — target/source has other active ` +
          `connections; retrying…`,
      );
      await sleep(DB_RETRY_DELAY_MS);
    }
  }
  throw new Error(`[e2e] ${label} failed after ${DB_MAX_ATTEMPTS} attempts: ${String(lastErr)}`);
}

/**
 * Terminate any backends on `dbName` (own connections only — never touches
 * the pinned `km_e2e` template's connections) and DROP it. The DROP is
 * retried on contention (a connection can race in between the terminate and
 * the drop). Used by both global-setup (pre-clone reset) and global-teardown
 * (post-run cleanup).
 */
export async function terminateAndDropDb(dbName: string): Promise<void> {
  sudoPsqlExec(
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity " +
      "WHERE datname = :'db' AND pid <> pg_backend_pid();",
    { db: dbName },
  );
  await withContentionRetry(`DROP DATABASE ${dbName}`, () =>
    sudoPsqlExec('DROP DATABASE IF EXISTS :"db";', { db: dbName }),
  );
}
