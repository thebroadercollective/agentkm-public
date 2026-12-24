// W11-DEL DEL-7 lane harness — globalTeardown: removes every row the seed and the run wrote and FAILS the run unless
// every km table's row count is back to the seed's first reading (a dirty lane database must never pass quietly).
import { execFileSync } from "node:child_process";

import { REPO_ROOT, laneEnv, setLevers } from "./harness";

export default async function globalTeardown(): Promise<void> {
  const lane = laneEnv();
  setLevers("off");
  execFileSync(
    lane.python,
    ["-m", "tests.support.lane_e2e_api", "clean", "--run-root", lane.runRoot],
    { cwd: REPO_ROOT, env: lane.pyEnv, stdio: "inherit" },
  );
}
