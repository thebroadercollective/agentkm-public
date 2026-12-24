"""Resume determinism (plan §3 P1 exit; §13 NEW-m5): the runner daemon AND its worker are killed by their
recorded PIDs mid-item, the daemon is restarted, and the final
non-superseded calls + outputs equal an uninterrupted run's."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from tests.capture_helpers import FakeLLM
from tests.runner_harness import Store

SUITE = "extract"


def _canon_calls(st: Store, run_id: str) -> list[str]:
    return sorted(
        json.dumps([c["item_id"], c["step"], c["alias"], c["request"], c["response"]])
        for c in st.calls(run_id, SUITE, superseded=0)
    )


def _daemon(st: Store) -> subprocess.Popen[bytes]:
    env = {**os.environ, **st.env()}
    for k in ("KM_DATABASE_URL", "KM_DISPATCH_URL"):
        env.pop(k, None)
    return subprocess.Popen(
        [sys.executable, "-m", "kmeval.runner", "--once", "--poll-s", "0.2", "--no-score"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _gone(pid: int, timeout: float = 30.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
        except (FileNotFoundError, IndexError):
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


def test_kill_and_resume_matches_uninterrupted(tmp_path: Path) -> None:
    fake = FakeLLM(root="Fake/Cand-A", delay_s=0.25)
    fake.start()
    try:
        st = Store(tmp_path)
        # serial on purpose: the test catches the worker with one item done and the next mid-flight
        st.queue("ref", fake.base_url, [SUITE], concurrency=1)
        assert st.drive("ref") == "complete"

        st.queue("kill", fake.base_url, [SUITE], concurrency=1)
        d = _daemon(st)
        deadline = time.time() + 120
        killed = False
        worker_pid = -1
        while time.time() < deadline:
            rows = {
                r["item_id"]: r["status"]
                for r in st.conn.execute("SELECT item_id, status FROM item_status WHERE run_id='kill'")
            }
            running = [i for i, s in rows.items() if s == "running"]
            if "done" in rows.values() and running:
                n_calls = st.conn.execute(
                    "SELECT COUNT(*) FROM calls WHERE run_id='kill' AND item_id=?", (running[0],)
                ).fetchone()[0]
                if n_calls >= 1:
                    worker_pid = int((st.runs / "kill" / f"{SUITE}.pid").read_text())
                    os.kill(d.pid, signal.SIGKILL)  # the daemon PID we started
                    os.kill(worker_pid, signal.SIGKILL)  # the worker PID it recorded
                    killed = True
                    break
            time.sleep(0.05)
        assert killed, "never caught the worker mid-item"
        d.wait(timeout=30)
        assert _gone(worker_pid)
        assert st.conn.execute("SELECT status FROM runs WHERE id='kill'").fetchone()[0] == "running"

        d2 = _daemon(st)
        assert d2.wait(timeout=300) == 0
        assert st.conn.execute("SELECT status FROM runs WHERE id='kill'").fetchone()[0] == "complete"
    finally:
        fake.stop()

    superseded = st.calls("kill", SUITE, superseded=1)
    assert superseded, "the interrupted item's partial calls must be kept, marked superseded"
    assert _canon_calls(st, "kill") == _canon_calls(st, "ref")
    assert st.outputs("kill", SUITE) == st.outputs("ref", SUITE)
    assert {s for s, _ in st.outputs("kill", SUITE).values()} == {"done"}
