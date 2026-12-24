"""Runner integration (FIX1): generation -> scoring subprocess per suite, resume rules, run lifecycle.

The REAL daemon drives the REAL worker and the REAL ``python -m kmeval.runner.score`` subprocess against the
stub candidate (:class:`kmeval.testing.StubServer`) and the stub judge (:class:`kmeval.testing.stub_judge`).
No model call.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kmeval.runner import common, daemon
from kmeval.scoring import current_scoring, scoring_header, scoring_suites
from kmeval.testing import StubServer
from kmeval.testing.stub_judge import StubJudge
from kmeval.testing.stub_llm import SERVED_NAME
from tests.runner_harness import Store

SUITES3 = ["extract", "generate", "adjudication"]


def test_generate_then_score_every_suite_into_one_current_scoring(tmp_path: Path) -> None:
    with StubServer() as stub, StubJudge() as judge:
        st = Store(tmp_path)
        st.queue("r1", stub.base_url, SUITES3, model=SERVED_NAME)
        env = {"KMEVAL_JUDGE_BASE_URL": judge.base_url + "/v1", "KMEVAL_JUDGE_API_KEY": "k"}
        assert st.drive("r1", score=True, env=env) == "complete"
        assert judge.posts > 0
    row = st.conn.execute("SELECT status, finished_at, error FROM runs WHERE id='r1'").fetchone()
    assert row["status"] == "complete" and row["finished_at"] is not None and row["error"] is None
    sid = current_scoring(st.conn, "r1")
    assert sid is not None and scoring_suites(st.conn, sid) == SUITES3
    head = scoring_header(st.conn, sid)
    assert head["judge_id"] == "km-verify=kmeval-stub-judge"
    assert set(head["judge_canary"]) == {"extract", "generate"}  # adjudication has no judge
    prog = common.read_progress(st.conn, "r1")
    for s in SUITES3:
        assert prog[s]["stage"] == "done" and prog[s]["status"] == "done" and prog[s]["scoring_id"] == sid
        assert isinstance(prog[s]["issues"], dict)
        n = st.conn.execute(
            "SELECT COUNT(*) FROM item_results WHERE scoring_id=? AND suite=?", (sid, s)
        ).fetchone()[0]
        assert n > 0, s
    # the scorer's reserved rows (adjudication confidence histogram) went in through the driver hook
    hist = st.conn.execute(
        "SELECT COUNT(*) FROM run_metrics WHERE scoring_id=? AND metric LIKE '_conf_hist%'", (sid,)
    ).fetchone()[0]
    assert hist > 0
    # no pid file is left behind by a finished worker or scorer
    assert not list((st.runs / "r1").glob("*.pid"))


def test_scoring_failure_fails_the_run(tmp_path: Path) -> None:
    """extract needs the judge: with none configured its scorer is unavailable -> the run fails (never a
    silent 'complete' without scores)."""
    with StubServer() as stub:
        st = Store(tmp_path)
        st.queue("r2", stub.base_url, ["extract"], model=SERVED_NAME)
        assert st.drive("r2", score=True, env={"KMEVAL_JUDGE_BASE_URL": ""}) == "failed"
    row = st.conn.execute("SELECT error, finished_at FROM runs WHERE id='r2'").fetchone()
    assert "scoring extract exited" in row["error"] and row["finished_at"] is not None
    prog = common.read_progress(st.conn, "r2")["extract"]
    assert prog["status"] == "failed"
    # v1.3 (UI review M3): the suite carries the reason the UI shows next to its panel
    assert prog["last_error"] == row["error"]


def _prepare(st: Store, run_id: str, monkeypatch: pytest.MonkeyPatch) -> common.RunSpec:
    for k, v in st.env().items():
        monkeypatch.setenv(k, v)
    row = st.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return daemon.prepare_run(st.conn, row)


def test_resume_reuses_run_json_and_fails_on_an_identity_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 3: a resume never rewrites run.json / the per-run km.toml; a candidate whose root (or
    window) changed between start and resume FAILS the run."""
    with StubServer(root="Org/Cand-A") as a, StubServer(root="Org/Cand-B") as b:
        st = Store(tmp_path)
        st.queue("r3", a.base_url, ["adjudication"], model=SERVED_NAME)
        spec = _prepare(st, "r3", monkeypatch)
        rdir = st.runs / "r3"
        before = {
            p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (rdir / "run.json", rdir / "km.toml")
        }
        assert spec.candidate_root == "Org/Cand-A"
        # the same serve: resume reuses the spec verbatim
        st.conn.execute("UPDATE runs SET status='queued' WHERE id='r3'")
        again = _prepare(st, "r3", monkeypatch)
        assert again == spec
        after = {
            p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (rdir / "run.json", rdir / "km.toml")
        }
        assert after == before
        # a re-serve with a different root at the endpoint: the run fails, nothing is rewritten
        st.conn.execute("UPDATE runs SET status='queued', endpoint_url=? WHERE id='r3'", (b.base_url,))
        for k, v in st.env().items():
            monkeypatch.setenv(k, v)
        assert daemon.drive_run(st.conn, "r3", poll_s=0.1, score=False) == "failed"
    row = st.conn.execute("SELECT error, finished_at FROM runs WHERE id='r3'").fetchone()
    assert "candidate identity changed across resume" in row["error"] and row["finished_at"] is not None
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (rdir / "run.json", rdir / "km.toml")
    } == before


def test_preflight_record_is_the_identity_and_item_width_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 2: the daemon reads root / max_model_len / item_width from THE preflight record
    (no second live read; the endpoint here is dead)."""
    st = Store(tmp_path)
    pf = {
        "root": "Org/Weights",
        "max_model_len": 32768,
        "checks": [],
        "proposed_deviations": [],
        "item_width": 2,
    }
    st.queue("r4", "http://127.0.0.1:9/v1", ["adjudication"], model=SERVED_NAME, preflight=pf)
    spec = _prepare(st, "r4", monkeypatch)
    assert (spec.candidate_root, spec.max_model_len, spec.item_width) == ("Org/Weights", 32768, 2)
    devs = json.loads(st.conn.execute("SELECT deviations FROM runs WHERE id='r4'").fetchone()[0])
    d9 = [d for d in devs if d["id"] == "D9"]
    assert {d["key"] for d in d9} == {
        "composer.context_window_tokens",
        "extraction.context_window_tokens",
        "synth.overview_context_window_tokens",
    }
    assert all("suite" not in d for d in devs)  # applied per-run rows apply to every suite
    assert os.path.isfile(spec.km_toml)
