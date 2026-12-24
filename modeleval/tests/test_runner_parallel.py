"""Parallel runs (owner, session 140): runs queue behind one another ONLY when their candidates share a
host:port AND a model name; every other pair runs at once. Unit tests of the serve key and the start rule,
then the REAL daemon driving two fake candidates."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.runner import common, daemon, worker
from tests.capture_helpers import FakeLLM
from tests.runner_harness import Store


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("http://gw:4000/v1", "http://GW:4000/v1/", True),  # host case and the path are ignored
        ("http://gw/v1", "http://gw:80/other", True),  # a missing port is the scheme default
        ("https://gw/v1", "https://gw:443", True),
        ("http://gw:4000/v1", "http://gw:4001/v1", False),  # another port is another serve
        ("http://gw:4000/v1", "http://gw2:4000/v1", False),
        ("http://gw/v1", "https://gw/v1", False),  # 80 vs 443
    ],
)
def test_serve_key_is_host_port(a: str, b: str, same: bool) -> None:
    assert (common.serve_key(a, "m") == common.serve_key(b, "m")) is same


def test_serve_key_includes_the_model() -> None:
    assert common.serve_key("http://gw:4000/v1", "km-a") != common.serve_key("http://gw:4000/v1", "km-b")
    assert common.serve_key("http://gw:4000/v1", " km-a ") == common.serve_key("http://gw:4000/v1", "km-a")


def _row(conn, rid: str, status: str, url: str, model: str, created: float) -> None:
    with db.tx(conn):
        conn.execute(
            "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url,"
            " candidate_model, suites, pack_ids, km_sha) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rid, created, status, f"M {rid}", "fp8", url, model, '["extract"]', '{"extract": "p"}', "x"),
        )


def test_start_rule_queues_only_same_host_port_and_model(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.db")
    _row(conn, "a", "running", "http://gw:4000/v1", "km-x", 1.0)
    _row(conn, "b", "queued", "http://gw:4000/v1/", "km-x", 2.0)  # same serve as a: waits
    _row(conn, "c", "queued", "http://gw:4000/v1", "km-y", 3.0)  # same host:port, other model: runs
    _row(conn, "d", "queued", "http://gw:4001/v1", "km-x", 4.0)  # other port, same model: runs
    _row(conn, "e", "queued", "http://gw:4000/v1", "km-y", 5.0)  # behind c (queued earlier, same key)
    _row(conn, "f", "paused", "http://other:1/v1", "km-z", 0.5)  # a paused run holds nothing
    _row(conn, "g", "queued", "http://other:1/v1", "km-z", 6.0)
    active = {"a": common.serve_key("http://gw:4000/v1", "km-x")}
    got = [rid for rid, _ in daemon.startable_runs(conn, include_running=False, active=active)]
    assert got == ["c", "d", "g"]
    b, e = common.blocking_run(conn, "b"), common.blocking_run(conn, "e")
    assert b is not None and b["id"] == "a"
    assert e is not None and e["id"] == "c"
    assert common.blocking_run(conn, "c") is None
    assert common.blocking_run(conn, "g") is None
    # a run of ours still winding down (paused, worker finishing in-flight calls) keeps holding its key
    with db.tx(conn):
        conn.execute("UPDATE runs SET status='paused' WHERE id='a'")
    assert common.blocking_run(conn, "b") is None
    got = [rid for rid, _ in daemon.startable_runs(conn, include_running=False, active=active)]
    assert "b" not in got
    assert [rid for rid, _ in daemon.startable_runs(conn, include_running=False, active={})][0] == "b"


def test_start_up_resumes_left_behind_runs_first(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.db")
    _row(conn, "q", "queued", "http://gw:4000/v1", "km-x", 1.0)
    _row(conn, "r", "running", "http://gw:4000/v1", "km-x", 2.0)  # a dead daemon's run, same key
    assert [rid for rid, _ in daemon.startable_runs(conn, include_running=True, active={})] == ["r"]
    assert [rid for rid, _ in daemon.startable_runs(conn, include_running=False, active={})] == []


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


def _span(st: Store, rid: str) -> tuple[float, float, str]:
    r = st.conn.execute("SELECT started_at, finished_at, status FROM runs WHERE id=?", (rid,)).fetchone()
    return float(r["started_at"]), float(r["finished_at"]), str(r["status"])


def test_daemon_runs_different_serves_in_parallel_and_same_serve_in_turn(tmp_path: Path) -> None:
    f1 = FakeLLM(root="Fake/Cand-A", delay_s=0.3)
    f2 = FakeLLM(root="Fake/Cand-B", delay_s=0.3)
    f1.start()
    f2.start()
    try:
        st = Store(tmp_path)
        st.queue("one", f1.base_url, ["extract"], concurrency=1)
        st.queue("two", f2.base_url, ["extract"], concurrency=1)  # another port: parallel with "one"
        st.queue("three", f1.base_url, ["extract"], concurrency=1)  # same serve as "one": after it
        d = _daemon(st)
        assert d.wait(timeout=240) == 0
        s1, e1, st1 = _span(st, "one")
        s2, e2, st2 = _span(st, "two")
        s3, _e3, st3 = _span(st, "three")
        assert (st1, st2, st3) == ("complete", "complete", "complete")
        assert s2 < e1 and s1 < e2, "runs on different serves overlap"
        assert s3 >= e1, "a run on the same host:port + model waits for the earlier one"
    finally:
        f1.stop()
        f2.stop()


def test_a_slow_thread_never_writes_an_older_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two items end side by side; the first one's token sum takes long. The run must end on "2 done", not "1
    done" (test_all_suites_end_to_end failed on it in 11 of 48 runs under load)."""
    st = Store(tmp_path)
    st.queue("r1", "http://x", ["extract"])
    first_reads, go_on = threading.Event(), threading.Event()

    def tokens(*_a: Any) -> int:
        if not first_reads.is_set():
            first_reads.set()
            go_on.wait(10)
        return 0

    monkeypatch.setattr(worker, "_out_tokens", tokens)
    counter = {"done": 1}
    args = (st.conn, "r1", "extract", threading.Lock(), threading.Lock(), counter)
    slow = threading.Thread(target=worker._tell_done, args=args)
    slow.start()
    assert first_reads.wait(10)
    counter["done"] = 2
    quick = threading.Thread(target=worker._tell_done, args=args)
    quick.start()
    quick.join(0.3)
    go_on.set()
    slow.join(10)
    quick.join(10)
    assert common.read_progress(st.conn, "r1")["extract"]["done"] == 2
