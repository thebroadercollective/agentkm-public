// W11-DEL DEL-7 lane harness — globalSetup: seeds the lane database with synthetic rows (tests/support/lane_e2e_api.py
// seed: the row reading first, then the worlds, the held versions, the page and the login user) and starts with every
// lever OFF.
import { execFileSync } from "node:child_process";
import { mkdirSync } from "node:fs";

import { REPO_ROOT, laneEnv, setLevers } from "./harness";

export default async function globalSetup(): Promise<void> {
  const lane = laneEnv();
  mkdirSync(lane.runRoot, { recursive: true });
  setLevers("off");
  execFileSync(
    lane.python,
    ["-m", "tests.support.lane_e2e_api", "seed", "--run-root", lane.runRoot],
    { cwd: REPO_ROOT, env: lane.pyEnv, stdio: "inherit" },
  );
}
