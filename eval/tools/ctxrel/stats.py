"""Bootstrap statistics for the ctxrel verdict rules. Pure numpy, fixed seeds, sorted unit ids.

The shapes follow kmeval's (``modeleval/kmeval/stats/bootstrap.py``: paired bootstrap delta, the noise floor as the
95th percentile of |Δ mean| between two replicates, 95 % percentile intervals) and are re-implemented here rather than
imported: ``modeleval`` is its own tool tree and is not on this checkout's pyright / pytest path.

Every function is a pure function of its inputs and seed; a mapping is read in sorted key order, so insertion order
never changes a result.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

DEFAULT_SEED = 142_0804
DEFAULT_RESAMPLES = 2_000

Separation = Literal["pass", "fail", "inconclusive"]
Arr = NDArray[np.float64]


@dataclass(frozen=True)
class PairedDelta:
    delta: float
    lo: float
    hi: float
    n: int


@dataclass(frozen=True)
class NoiseFloor:
    """95th percentile of |Δ mean| between two replicates, with a nested-bootstrap 95 % interval."""

    value: float
    lo: float
    hi: float
    n: int


def _ci(dist: Arr) -> tuple[float, float]:
    return float(np.percentile(dist, 2.5)), float(np.percentile(dist, 97.5))


def resample_means(x: Arr, n: int, seed: int) -> Arr:
    """``n`` bootstrap means of ``x`` (same size, with replacement)."""
    if len(x) == 0:
        raise ValueError("cannot bootstrap an empty sample")
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n, len(x)))
    return x[idx].mean(axis=1)


def shared_diffs(a: Mapping[str, float], b: Mapping[str, float]) -> Arr:
    """a - b over the shared unit ids, in sorted id order."""
    ids = sorted(set(a) & set(b))
    if not ids:
        raise ValueError("no shared unit")
    return np.asarray([float(a[i]) - float(b[i]) for i in ids], dtype=np.float64)


def delta_ci(d: Arr, n: int = DEFAULT_RESAMPLES, seed: int = DEFAULT_SEED) -> PairedDelta:
    lo, hi = _ci(resample_means(d, n, seed))
    return PairedDelta(float(d.mean()), lo, hi, len(d))


def paired_delta(
    a: Mapping[str, float],
    b: Mapping[str, float],
    n: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> PairedDelta:
    """Paired bootstrap of mean(a - b) over the shared units."""
    return delta_ci(shared_diffs(a, b), n, seed)


def floor_value(d: Arr, n: int = DEFAULT_RESAMPLES, seed: int = DEFAULT_SEED) -> float:
    """The noise floor of a replicate difference vector: the 95th percentile of |bootstrap mean|."""
    return float(np.percentile(np.abs(resample_means(d, n, seed)), 95))


def noise_floor(
    rep1: Mapping[str, float],
    rep2: Mapping[str, float],
    n: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    n_outer: int = 100,
    n_inner: int = 500,
) -> NoiseFloor:
    """The noise floor from two replicates of the SAME arm (the second judged under another cache namespace, so the
    judge's own run-to-run variation is in it). Interval: ``n_outer`` outer unit resamples, each giving the 95th
    percentile of ``n_inner`` inner resamples."""
    d = shared_diffs(rep1, rep2)
    value = floor_value(d, n, seed)
    rng = np.random.default_rng(seed + 1)
    outer = np.empty(n_outer, dtype=np.float64)
    for i in range(n_outer):
        d_o = d[rng.integers(0, len(d), size=len(d))]
        outer[i] = np.percentile(np.abs(resample_means(d_o, n_inner, seed + 2 + i)), 95)
    lo, hi = _ci(outer)
    return NoiseFloor(value, lo, hi, len(d))


def separates(*, delta: float, lo: float, hi: float, threshold: float) -> Separation:
    """The three-way separation rule of a must-separate leg.

    ``pass``  — the difference exceeds the threshold AND its 95 % interval is wholly above 0;
    ``fail``  — the whole interval is at or below the threshold (the effect is not there, or is too small to count);
    ``inconclusive`` — anything else (never read as a pass)."""
    if lo > 0 and delta > threshold:
        return "pass"
    if hi <= threshold:
        return "fail"
    return "inconclusive"


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """The Wilson 95 % interval of k / n; (0, 1) when n is 0."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


# ------------------------------------------------------------------------------------------------ cluster gaps


@dataclass(frozen=True)
class ClassSums:
    """Per cluster (query), the sum and count of one class's grades — the sufficient statistics of a pooled class mean
    under a cluster bootstrap."""

    sums: Arr
    counts: Arr


def class_sums(by_cluster: Sequence[Sequence[float]]) -> ClassSums:
    return ClassSums(
        np.asarray([float(sum(v)) for v in by_cluster], dtype=np.float64),
        np.asarray([float(len(v)) for v in by_cluster], dtype=np.float64),
    )


def _ratio(cs: ClassSums, idx: NDArray[np.int64]) -> Arr:
    den = cs.counts[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, cs.sums[idx].sum(axis=1) / np.where(den > 0, den, 1.0), np.nan)


def gap_point(hi: ClassSums, lo: ClassSums) -> float | None:
    """mean(hi class) - mean(lo class), pooled over every chunk; None when either class is empty."""
    if hi.counts.sum() == 0 or lo.counts.sum() == 0:
        return None
    return float(hi.sums.sum() / hi.counts.sum() - lo.sums.sum() / lo.counts.sum())


def gap_dist(hi: ClassSums, lo: ClassSums, idx: NDArray[np.int64]) -> Arr:
    """The gap under each cluster resample of ``idx`` (rows = resamples); NaN where a resample left a class empty."""
    return _ratio(hi, idx) - _ratio(lo, idx)


def cluster_idx(n_clusters: int, n: int, seed: int) -> NDArray[np.int64]:
    if n_clusters == 0:
        raise ValueError("cannot bootstrap zero clusters")
    return np.random.default_rng(seed).integers(0, n_clusters, size=(n, n_clusters))


def nan_ci(dist: Arr) -> tuple[float, float] | None:
    ok = dist[np.isfinite(dist)]
    if len(ok) < max(20, len(dist) // 2):
        return None
    return _ci(ok)


def nan_floor(dist: Arr) -> float | None:
    ok = dist[np.isfinite(dist)]
    if len(ok) < max(20, len(dist) // 2):
        return None
    return float(np.percentile(np.abs(ok), 95))
