"""Score one (run, suite) in a FRESH process: ``python -m kmeval.runner.score --run R --suite S``.

The daemon starts it after the suite's generation finished, with ``KM_TOML`` = the run's own km.toml (the
generate scorer imports km's post-checks / language code, whose behaviour follows the config) and the judge
environment (``KMEVAL_JUDGE_BASE_URL``, ``KMEVAL_JUDGE_API_KEY`` | ``KMEVAL_JUDGE_KEY_FILE``,
``KMEVAL_JUDGE_ALIAS``, ``KMEVAL_JUDGE_CONCURRENCY``; adjudication needs no judge). It builds the suite scorer
with ``kmeval.scoring.<suite>.make_scorer(pack)`` and runs :func:`kmeval.scoring.core.score_run`, which writes
the units, metrics, issues, reserved rows and the pack calibration (noise floor / MDD) in one transaction.

One scoring row spans the run's suites: the first scored suite creates it (and makes it current), later suites
are appended to the run's current scoring. A suite already in the current scoring is not scored again (a
resumed run). Progress stages: score -> judge (suites with judge metrics, while the units are judged) ->
summarise (aggregation + bootstrap) -> done, with the scoring's issue counts.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from kmeval import db
from kmeval.registry import SUITES
from kmeval.runner import common


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} kmeval-score {msg}", flush=True)


class StagedScorer:
    """A suite scorer wrapper that reports the judge / summarise stages around ``units``."""

    def __init__(
        self, inner: Any, on_units: Callable[[], object], on_summarise: Callable[[], object]
    ) -> None:
        self.inner = inner
        self.suite: str = inner.suite
        self.scorer_version: str = inner.scorer_version
        self._on_units = on_units
        self._on_summarise = on_summarise
        if hasattr(inner, "reserved_rows"):
            self.reserved_rows = inner.reserved_rows

    def units(self, pack: Any, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]) -> Any:
        self._on_units()
        out = self.inner.units(pack, item_outputs, calls)
        self._on_summarise()
        return out

    def aggregate(self, units: Any) -> Any:
        return self.inner.aggregate(units)

    def judge_info(self) -> Any:
        return self.inner.judge_info()


def run(run_id: str, suite: str) -> int:
    if suite not in SUITES:
        raise SystemExit(f"unknown suite {suite!r}")
    rdir = common.run_dir(run_id)
    spec = common.RunSpec.read(rdir)
    common.trace_files(rdir, f"{suite}.score")
    os.environ["KM_TOML"] = spec.km_toml
    from kmeval.runner.worker import isolate_environment

    for note in isolate_environment():
        _log(note)

    from kmeval.packs import Pack
    from kmeval.scoring import current_scoring, score_run, scoring_suites

    conn = db.connect(common.db_path())
    pack = Pack(common.pack_dir(spec.pack_ids[suite]))
    sid = current_scoring(conn, run_id)
    if sid is not None and suite in scoring_suites(conn, sid):
        _log(f"run {run_id} suite {suite} already in scoring {sid}: nothing to do")
        common.update_progress(conn, run_id, suite, stage="done", status="done", scoring_id=sid)
        return common.EXIT_OK
    common.update_progress(conn, run_id, suite, stage="score", status="running", score_pid=os.getpid())
    uses_judge = any(m.judge for m in SUITES[suite].metrics)
    mod = importlib.import_module(f"kmeval.scoring.{suite}")
    scorer = StagedScorer(
        mod.make_scorer(pack),
        on_units=lambda: common.update_progress(
            conn, run_id, suite, stage="judge" if uses_judge else "score"
        ),
        on_summarise=lambda: common.update_progress(conn, run_id, suite, stage="summarise"),
    )
    t0 = time.time()
    sid = score_run(conn, run_id, suite, pack, scorer, scoring_id=sid, make_current=True)
    issues = {
        r["issue_id"]: int(r["count"])
        for r in conn.execute(
            "SELECT issue_id, count FROM issues WHERE scoring_id=? AND suite=?", (sid, suite)
        )
    }
    common.update_progress(conn, run_id, suite, stage="done", status="done", scoring_id=sid, issues=issues)
    _log(
        f"run {run_id} suite {suite} scored into {sid} in {time.time() - t0:.1f} s ({len(issues)} issue ids)"
    )
    return common.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.runner.score")
    ap.add_argument("--run", required=True)
    ap.add_argument("--suite", required=True)
    a = ap.parse_args(argv)
    try:
        with common.PidFile(common.run_dir(a.run) / f"{a.suite}.score.pid"):
            return run(a.run, a.suite)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return common.EXIT_ERROR if not isinstance(exc.code, int) else exc.code
    except Exception:  # noqa: BLE001 — the daemon fails the run; the traceback goes to the score log
        traceback.print_exc()
        return common.EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
