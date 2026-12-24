"""C2 cross-check (review finding 1, BLOCKER): score100 units are 0..100 from the scorer to the UI.

A 0..100 unit set goes through the REAL scoring core (``score_run``), the REAL compare (via the HTTP route)
and the server-written sentence; the printed delta / CI / noise floor / MDD must equal the raw values the
UI's gauge formats (``fmtValue`` / ``fmtDelta`` print score100 unscaled). The verdict block is pinned in
``frontend/src/test/fixtures/c2-compare.json``, which the UI test (``c2.test.ts``) feeds through the real
UI formatters. Regenerate the fixture with ``KMEVAL_REGEN_FIXTURES=1``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from kmeval.registry import metric
from kmeval.scoring import score_run
from tests.test_api_common import build_env
from tests.test_scoring_core_driver import FAST, FakeScorer, make_run, pack

FIXTURE = Path(__file__).resolve().parents[1] / "frontend" / "src" / "test" / "fixtures" / "c2-compare.json"
CAL = {"noise_floor": 2.0, "mdd": 5.0}


def _py_fmt_value(v: float) -> str:
    return f"{v:.1f}"


def _py_fmt_delta(v: float) -> str:
    return f"{v:+.1f}"


def test_score100_end_to_end_scorer_compare_sentence_ui_fixture(tmp_path: Path) -> None:
    env = build_env(tmp_path)
    conn = env.conn()
    p = pack(calibration=CAL, tmp=tmp_path)
    make_run(conn, "ref", name="Incumbent")
    make_run(conn, "cand", name="Candidate", shift=0.074)
    for rid in ("ref", "cand"):
        score_run(conn, rid, "extract", p, FakeScorer(scale=100.0), **FAST)
    # the stored unit scores are 0..100 (C2), not 0..1
    top = conn.execute("SELECT MAX(score) FROM item_results").fetchone()[0]
    assert 50.0 < top <= 100.0
    r = env.client.get("/api/compare", params={"runs": "ref,cand", "reference": "ref"})
    assert r.status_code == 200, r.text
    [v] = r.json()["suites"]["extract"]["verdicts"]
    assert 1.0 < v["delta"] < 10.0  # 0..100 points, never a 0..1 fraction nor x100 again
    assert v["noise_floor"] == 2.0 and v["mdd"] == 5.0
    fmt = metric("extract", "extraction_quality").fmt
    assert fmt == "score100"
    s = v["sentence"]
    assert f"{_py_fmt_delta(v['delta'])} [{_py_fmt_value(v['ci_lo'])}, {_py_fmt_value(v['ci_hi'])}]" in s
    assert f"noise floor {_py_fmt_value(2.0)}" in s and f"MDD {_py_fmt_value(5.0)}" in s
    block = {
        "fmt": fmt,
        "verdict": {
            k: v[k] for k in ("verdict", "delta", "ci_lo", "ci_hi", "noise_floor", "mdd", "sentence")
        },
    }
    if os.environ.get("KMEVAL_REGEN_FIXTURES") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(block, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == block
