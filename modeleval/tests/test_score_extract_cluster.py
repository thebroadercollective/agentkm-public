"""Lane L4x: the cluster bootstrap (DESIGN §4.4a) in kmeval.stats, its persistence in scoring.core
(``item_results.metrics._cluster``) and its use by compare."""

from __future__ import annotations

import dataclasses
import json
import random
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kmeval import db
from kmeval.compare import compare
from kmeval.packs import Pack
from kmeval.scoring import (
    META_CLUSTER,
    UnitResult,
    compute_suite_score,
    score_run,
    unit_cluster_map,
    unit_clusters,
)
from kmeval.stats import bootstrap_mean, noise_floor, paired_bootstrap_delta
from tests.test_scoring_core_driver import FAST, PACKS, FakeScorer, make_run


def _vals(
    n_clusters: int, per: int, seed: int, spread: float = 0.4
) -> tuple[dict[str, float], dict[str, str]]:
    """Strongly within-cluster-correlated values: a cluster level + small unit noise."""
    rnd = random.Random(seed)
    vals: dict[str, float] = {}
    cl: dict[str, str] = {}
    for g in range(n_clusters):
        base = rnd.uniform(-spread, spread)
        for k in range(per):
            u = f"c{g:02d}u{k}"
            vals[u] = base + rnd.uniform(-0.01, 0.01)
            cl[u] = f"c{g:02d}"
    return vals, cl


def test_singleton_clusters_equal_the_unit_bootstrap() -> None:
    vals, _ = _vals(30, 1, 1)
    single = {u: u for u in vals}
    a = bootstrap_mean(vals, n=3000, seed=4)
    b = bootstrap_mean(vals, n=3000, seed=4, clusters=single)
    assert a == pytest.approx(b, abs=1e-12)
    r1 = dict(vals)
    r2 = {u: v + 0.05 * ((k % 7) - 3) for k, (u, v) in enumerate(vals.items())}
    pa = paired_bootstrap_delta(r1, r2, n=2000, seed=3)
    pb = paired_bootstrap_delta(r1, r2, n=2000, seed=3, clusters=single)
    assert (pa.delta, pa.lo, pa.hi) == pytest.approx((pb.delta, pb.lo, pb.hi), abs=1e-12)


def test_cluster_ci_is_wider_on_correlated_units_and_point_unchanged() -> None:
    vals, cl = _vals(12, 6, 2)
    m_u, lo_u, hi_u = bootstrap_mean(vals, n=4000, seed=1)
    m_c, lo_c, hi_c = bootstrap_mean(vals, n=4000, seed=1, clusters=cl)
    assert m_c == m_u == pytest.approx(float(np.mean(list(vals.values()))))
    assert (hi_c - lo_c) > 1.8 * (hi_u - lo_u)  # ~sqrt(6) for perfectly correlated clusters of 6


def test_cluster_bootstrap_is_deterministic_and_order_free() -> None:
    vals, cl = _vals(10, 4, 3)
    a = bootstrap_mean(vals, n=1500, seed=9, clusters=cl)
    rev = dict(reversed(list(vals.items())))
    rcl = dict(reversed(list(cl.items())))
    assert bootstrap_mean(rev, n=1500, seed=9, clusters=rcl) == a
    assert bootstrap_mean(vals, n=1500, seed=10, clusters=cl) != a


def test_cluster_errors() -> None:
    vals, cl = _vals(3, 2, 4)
    del cl["c00u0"]
    with pytest.raises(ValueError, match="no cluster"):
        bootstrap_mean(vals, clusters=cl)
    with pytest.raises(ValueError, match="keyed by unit id"):
        bootstrap_mean([1.0, 2.0], clusters={"a": "x"})


def test_paired_delta_and_noise_floor_with_clusters() -> None:
    r1, cl = _vals(15, 4, 5)
    rnd = random.Random(7)
    shift = {f"c{g:02d}": rnd.uniform(-0.2, 0.2) for g in range(15)}
    r2 = {u: v + shift[cl[u]] for u, v in r1.items()}
    pu = paired_bootstrap_delta(r2, r1, n=3000, seed=2)
    pc = paired_bootstrap_delta(r2, r1, n=3000, seed=2, clusters=cl)
    assert pc.delta == pytest.approx(pu.delta)
    assert (pc.hi - pc.lo) > 1.5 * (pu.hi - pu.lo)
    assert paired_bootstrap_delta(r2, r1, n=3000, seed=2, clusters=cl) == pc
    nu = noise_floor(r1, r2, n=2000, n_outer=30, n_inner=200)
    nc = noise_floor(r1, r2, n=2000, n_outer=30, n_inner=200, clusters=cl)
    assert nc.value > nu.value and nc.n == nu.n == 60
    assert noise_floor(r1, r2, n=2000, n_outer=30, n_inner=200, clusters=cl) == nc
    # only shared units are resampled; a cluster mapping may name extra units
    r3 = {u: v for u, v in r2.items() if not u.startswith("c00")}
    p3 = paired_bootstrap_delta(r3, r1, n=500, tolerance=0.2, clusters=cl)
    assert p3.n == 56


# ------------------------------------------------------------------------------------------ core + compare


class ClusteredFake(FakeScorer):
    """The driver test's FakeScorer with every unit clustered by its item (20 units per item)."""

    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        return [
            dataclasses.replace(u, cluster_id=u.item_id) for u in super().units(pack, item_outputs, calls)
        ]


def _pack() -> Pack:
    return Pack(PACKS / "extract-trivial")


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "k.db")


def test_cluster_persisted_and_headline_ci_clustered(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1")
    sid = score_run(conn, "r1", "extract", _pack(), ClusteredFake(), **FAST)
    rows = conn.execute(
        "SELECT unit_id, item_id, metrics FROM item_results WHERE scoring_id = ?", (sid,)
    ).fetchall()
    assert rows and all(json.loads(r["metrics"])[META_CLUSTER] == r["item_id"] for r in rows)
    assert unit_clusters(conn, sid, "extract") == {r["unit_id"]: r["item_id"] for r in rows}
    assert set(unit_clusters(conn, sid, "extract", "ru").values()) == {"x-ru"}
    plain = compute_suite_score("r1", "extract", _pack(), FakeScorer(), *_io(conn, "r1"), **FAST)
    clus = compute_suite_score("r1", "extract", _pack(), ClusteredFake(), *_io(conn, "r1"), **FAST)
    h_p = plain.metrics["extraction_quality"]["all"]
    h_c = clus.metrics["extraction_quality"]["all"]
    assert h_p[0] == pytest.approx(h_c[0])
    # the three trivial items carry IDENTICAL score lists, so every cluster resample has the same mean:
    # the clustered CI collapses onto the point while the unit bootstrap's does not
    assert h_c[1] == pytest.approx(h_c[0]) and h_c[2] == pytest.approx(h_c[0])
    assert h_p[1] is not None and h_p[2] is not None and (h_p[2] - h_p[1]) > 0.05
    ref = bootstrap_mean(
        {u.unit_id: float(u.score) for u in clus.units if u.score is not None},
        n=FAST["n_resamples"],
        clusters=unit_cluster_map(clus.units),
    )
    assert h_c[:3] == ref
    # metric CIs resample clusters too: a per-language CI with ONE cluster is degenerate
    tr = clus.metrics["truncation_rate"]["en"]
    assert tr[1] == tr[2] == tr[0]


def _io(conn: sqlite3.Connection, run_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from kmeval.scoring.core import load_calls, load_item_outputs

    return load_item_outputs(conn, run_id, "extract", _pack()), load_calls(conn, run_id, "extract")


def test_unclustered_units_unchanged_and_reserved_key_refused(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1")
    sid = score_run(conn, "r1", "extract", _pack(), FakeScorer(), **FAST)
    assert unit_clusters(conn, sid, "extract") == {}
    m = conn.execute("SELECT metrics FROM item_results WHERE scoring_id = ? LIMIT 1", (sid,)).fetchone()[0]
    assert META_CLUSTER not in json.loads(m)

    class Bad(FakeScorer):
        def units(self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]):
            us = super().units(pack, item_outputs, calls)
            return [dataclasses.replace(us[0], metrics={**us[0].metrics, META_CLUSTER: "x"}), *us[1:]]

    with pytest.raises(ValueError, match="reserved"):
        compute_suite_score("r1", "extract", _pack(), Bad(), *_io(conn, "r1"), **FAST)


def test_compare_uses_the_cluster_bootstrap(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1")
    make_run(conn, "r2", shift=0.05)
    s1 = score_run(conn, "r1", "extract", _pack(), ClusteredFake(), **FAST)
    s2 = score_run(conn, "r2", "extract", _pack(), ClusteredFake(), **FAST)
    out = compare(conn, ["r1", "r2"], "r1", n_resamples=2000, sig_resamples=500)
    assert "refused" not in out, out
    v = out["suites"]["extract"]["verdicts"][0]
    from kmeval.scoring import unit_scores

    a, b = unit_scores(conn, s2, "extract"), unit_scores(conn, s1, "extract")
    want = paired_bootstrap_delta(a, b, n=2000, seed=1390, clusters=unit_clusters(conn, s1, "extract"))
    plain = paired_bootstrap_delta(a, b, n=2000, seed=1390)
    assert (v["delta"], v["ci_lo"], v["ci_hi"]) == (want.delta, want.lo, want.hi)
    assert (want.lo, want.hi) != (plain.lo, plain.hi)
