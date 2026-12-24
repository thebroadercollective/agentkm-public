// W11-DEL DEL-7 — the LANE-DATABASE e2e harness's shared helpers (playwright.lane.config.ts; REVIEW-DEL7-code section
// 7, H-1 .. H-5). The API is this checkout's code serving this checkout's built SPA against a km_test* lane database
// (tests/support/lane_e2e_api.py); never km, km_personal or km_e2e.
//
//   KM_DATABASE_URL       the lane database (refused unless its name starts with km_test, and never km_e2e*)
//   KM_E2E_LANE_RUN_ROOT  an absolute run directory: seed.json (ids only), levers.json, the row readings, and
//                         local-only/ (the run's file roots and Playwright's output)
//   KM_E2E_LANE_PORT      the API's port (default 8765; never 8000, the other harness, nor 8080, the live API)
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(HERE, "..", "..", "..");
/** The closed local port the API's gateway and dispatcher URLs name (no model call can leave the API). */
export const CLOSED_URL = "http://127.0.0.1:9";

export interface Lane {
  runRoot: string;
  port: number;
  dsn: string;
  database: string;
  python: string;
  /** The environment of every Python step: the lane DSN, this checkout's code first, no model plane. */
  pyEnv: NodeJS.ProcessEnv;
}

/** The lane run's settings, or an Error that says which one is wrong (nothing has run yet). */
export function laneEnv(): Lane {
  const dsn = process.env.KM_DATABASE_URL ?? "";
  if (!dsn)
    throw new Error("KM_DATABASE_URL is not set: point it at the lane database (km_test_<lane>)");
  let database: string;
  try {
    database = decodeURIComponent(new URL(dsn).pathname.replace(/^\//, ""));
  } catch {
    throw new Error("KM_DATABASE_URL does not parse");
  }
  if (!database.startsWith("km_test") || database.startsWith("km_e2e") || new URL(dsn).search) {
    throw new Error(
      `KM_DATABASE_URL names ${JSON.stringify(database)}: only a km_test* lane database`,
    );
  }
  const runRoot = process.env.KM_E2E_LANE_RUN_ROOT ?? "";
  if (!path.isAbsolute(runRoot))
    throw new Error("KM_E2E_LANE_RUN_ROOT must be an absolute directory");
  const port = Number(process.env.KM_E2E_LANE_PORT ?? 8765);
  if (!Number.isInteger(port) || port === 8000 || port === 8080) {
    throw new Error(
      `KM_E2E_LANE_PORT ${port}: not 8000 (the other harness) nor 8080 (the live API)`,
    );
  }
  const pyEnv: NodeJS.ProcessEnv = {
    ...process.env,
    KM_DATABASE_URL: dsn,
    PYTHONPATH: `${path.join(REPO_ROOT, "src")}:${REPO_ROOT}`,
    KM_LLM_BASE_URL: CLOSED_URL,
    KM_LLM_API_KEY: "",
    KM_DISPATCH_URL: CLOSED_URL,
    KM_GATEWAY_LEDGER: "0",
    KM_GATEWAY_LEDGER_REFUSE_DEFAULT: "1",
  };
  return {
    runRoot,
    port,
    dsn,
    database,
    python: path.join(REPO_ROOT, ".venv", "bin", "python"),
    pyEnv,
  };
}

/** One seeded world's ids (tests/integration/test_removal_core.py's World; synthetic `rmcore` rows). */
export interface SeededWorld {
  tag: string;
  D1: string;
  D2: string;
  C1: string;
  C2: string;
  D3: string;
  c1: string;
  c2: string;
  k1: string;
}

export interface Seed {
  database: string;
  run: string;
  login: { user_id: string; display: string; password: string };
  worlds: Record<"A" | "B" | "VR" | "VK" | "VD" | "VQ" | "S", SeededWorld>;
  held: Record<"VR" | "VK" | "VD" | "VQ", string>;
  /** intake's open {new, old} review item of each held version (km.review_items.item_id) */
  items: Record<"VR" | "VK" | "VD" | "VQ", string>;
  page: { page_id: string; entity_id: string };
  /** a published page whose marker's fact left the store without a removal (E-6, C-8) */
  updated_page: { page_id: string; entity_id: string };
}

/** The seed's record (written by globalSetup). */
export function seedRecord(): Seed {
  const { runRoot } = laneEnv();
  return JSON.parse(readFileSync(path.join(runRoot, "seed.json"), "utf-8")) as Seed;
}

/** Turns the lane API's removal levers on or off for the next request (the server reads the file per request). */
export function setLevers(mode: "on" | "off"): void {
  const { runRoot } = laneEnv();
  writeFileSync(path.join(runRoot, "levers.json"), JSON.stringify({ removal: mode }));
}
